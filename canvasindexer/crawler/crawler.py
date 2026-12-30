import datetime
import dateutil.parser
import json
import stat
import os
from collections import OrderedDict
from urllib.parse import urlsplit
from canvasindexer.models import (db, Term, Canvas, Curation, FacetList,
                                  TermCanvasAssoc, TermCurationAssoc, CrawlLog,
                                  CanvasParentMap, PendingCuration,
                                  create_tables)
from canvasindexer.crawler.enhancer import post_job
from canvasindexer.crawler import iiif_compat as ic
from canvasindexer.crawler.fetch import (USER_AGENT, get_json,  # noqa: F401
                                         reset_host_failures)
from canvasindexer.locks import index_lock
from sqlalchemy import desc, not_
from canvasindexer.config import Cfg

cfg = Cfg()

# hourly retries for about a week before giving up on a curation
MAX_ATTEMPTS = 168


class CurationUnavailable(Exception):
    pass


def build_facet_list():
    """ From the current DB state, pre build the response for requests to the
        /facets path.
    """

    terms = db.session.query(Term).filter(not_(Term.term == cfg.e_term()))
    terms = terms.join(TermCanvasAssoc)
    terms = terms.filter(TermCanvasAssoc.metadata_type == 'canvas').all()
    facet_map = {}
    for term in terms:
        if term.qualifier not in facet_map:
            facet_map[term.qualifier] = []
        if term.term not in facet_map[term.qualifier]:
            facet_map[term.qualifier].append(term.term)

    # create
    pre_facets = {}
    for label, vals in facet_map.items():
        assocs = db.session.query(TermCanvasAssoc).join(Term)
        assocs = assocs.filter(TermCanvasAssoc.metadata_type == 'canvas',
                               TermCanvasAssoc.term_id == Term.id,
                               Term.qualifier == label).all()
        facet = OrderedDict()
        facet['label'] = label
        # create
        facet['value'] = []
        for val in vals:
            unkown_count = 0
            human_count = 0
            machine_count = 0
            for a in assocs:
                if a.term.term == val:
                    if a.actor == 'human':
                        human_count += 1
                    elif a.actor == 'machine':
                        machine_count += 1
                    else:
                        # unkown_count += 1
                        human_count += 1
                        # Currently the API part of Canvas Indexer works with
                        # the assumption that unknown metadata is human
                        # generated. Since build_facet_list pre generates a
                        # reply of the API, unknown is treated as human here
                        # as well
        # agents are humans.
            # unknwon actor
            if unkown_count > 0:
                entry = OrderedDict()
                entry['label'] = val
                entry['value'] = unkown_count
                facet['value'].append(entry)
            # human actor
            if human_count > 0:
                entry = OrderedDict()
                entry['label'] = val
                entry['value'] = human_count
                entry['agent'] = 'human'
                facet['value'].append(entry)
            # machine actor
            if machine_count > 0:
                entry = OrderedDict()
                entry['label'] = val
                entry['value'] = machine_count
                entry['agent'] = 'machine'
                facet['value'].append(entry)
        # sort
        if label in cfg.facet_value_sort_alphanum():
            facet['value'] = sorted(facet['value'],
                                    key=lambda k: k['label'],
                                    reverse=False)
        elif label in cfg.facet_value_sort_frequency() or True:
            # default                                      ↑
            facet['value'] = sorted(facet['value'],
                                    key=lambda k: k['value'],
                                    reverse=True)
        if label in cfg.custom_value_sorts():
            # custom sorting is done in addition to freq/alhpanum, this means
            # that all values not specified in the custom sort will be sorted
            # as specified in the 'api' config section or according to the
            # default by frequency
            top_labels = cfg.custom_value_sorts()[label]['sort_top']
            bottom_labels = cfg.custom_value_sorts()[label]['sort_bottom']
            dictionary = OrderedDict()
            for item in facet['value']:
                dictionary[item['label']] = item
            facet['value'] = custom_sort(dictionary, top_labels, bottom_labels)

        pre_facets[label] = facet


    # order
    facets = custom_sort(pre_facets,
                         cfg.facet_label_sort_top(),
                         cfg.facet_label_sort_bottom())

    ret = {}
    ret['facets'] = facets

    return ret


def custom_sort(dictionary, sort_top_labels, sort_bottom_labels):
    """ Given a dictionary in the form of

            {'<a_label>': {
                          'label': '<a_label>'
                          'value': '<a_value>'
                          },
                          ...
            }

        and two lists (for top and bottom)

            ['<a_label>', '<c_label>', '<b_label>', ...]

        return a list of the dictonaries values ordered

            <all top items found in dictionary, in the given order>
            <others>
            <all bottom items found in dictionary, in the given order>
    """

    ret = []
    for l in sort_top_labels:
        if l in dictionary:
            ret.append(dictionary[l])
    for label, facet in dictionary.items():
        if label not in sort_top_labels + sort_bottom_labels:
            ret.append(facet)
    for l in sort_bottom_labels:
        if l in dictionary:
            ret.append(dictionary[l])
    return ret


def get_attrib_uri(json_dict, attrib):
    """ Get the URI for an attribute.
    """

    url = None
    if type(json_dict.get(attrib)) == str:
        url = json_dict[attrib]
    elif type(json_dict.get(attrib)) == dict:
        if json_dict[attrib].get('id', False):
            url = json_dict[attrib]['id']
        elif json_dict[attrib].get('@id', False):
            url = json_dict[attrib]['@id']
    return url


def is_public_only(url):
    """ Whether url may only be retrieved from a publicly routable address.
        Not if it is on a server named in as_sources: curations are usually
        on the same one as the Activity Stream, possibly within a LAN.
    """

    def server(u):
        parts = urlsplit(u)
        return parts.scheme, parts.netloc

    if cfg.allow_private_addresses():
        return False
    return not isinstance(url, str) or server(url) not in [
        server(source) for source in cfg.as_sources()]


def get_referenced(json_dict, attrib, public_only=None):
    """ Get a value (of an attribute in a dict) that is not included in its
        entirety but just referenced by a URI or an object with a URI as its
        id.

        Returns the sentinel string '{}' (and logs why) unless the response
        is HTTP 200 with a JSON object as its body.
    """

    url = get_attrib_uri(json_dict, attrib)
    try:
        if public_only is None:
            public_only = is_public_only(url)
        parsed = get_json(url, public_only=public_only)
    except Exception as e:
        log('Could not dereference resource at {}. Error {}: {}.'.format(
            url, e.__class__.__name__, e))
        return '{}'
    if not isinstance(parsed, dict):
        log('Resource at {} did not return a JSON object (got {}).'.format(
            url, type(parsed).__name__))
        return '{}'
    return parsed


def metadata_list(doc):
    """ A document's `metadata`, or [] if it is missing or not a list. """

    metadata = doc.get('metadata')
    return metadata if isinstance(metadata, list) else []


def get_img_compliance_level(profile):
    """ Try to figure out the IIIF Image API compliance level given the
        `profile` value from a info.json.
    """

    lvl = ic.compliance_level(profile)
    if lvl == -1:
        log('Could not find compliance level in info.json.')
    return lvl


def thumbnail_url(service_id, canvas_uri, width, height, compliance_lvl,
                  canvas_dict, version, quality='default', fmt='jpg'):
    """ Create a URL for a thumbnail image.
    """

    can_uri_parts = canvas_uri.split('#xywh=')
    region = 'full'
    if len(can_uri_parts) == 2:
        region = can_uri_parts[1]
    if compliance_lvl >= 2:
        size = '!{},{}'.format(width, height)  # !200,200
    elif compliance_lvl == 1:
        size = '{},'.format(width)  # 200,
    elif compliance_lvl == 0:
        thumb = ic.canvas_thumbnail(canvas_dict)
        if thumb:
            # Special case that e.g. Getty uses. Example:
            # https://data.getty.edu/museum/api/iiif/287186/manifest.json
            return thumb
        size = ic.full_size(version)
    else:
        size = '!{},{}'.format(width, height)  # compliance level unknown
    return ic.image_url(service_id, region, size, quality, fmt)


def build_canvas_doc(man, cur_can):
    """ Given a manifest (IIIF Presentation 2 or 3) and canvas cutout
        dictionary, build a document (OrderedDict) with all information
        necessary to display the cutout as a search result.
    """

    doc = OrderedDict()
    doc['manifestUrl'] = ic.get_id(man)
    doc['manifestLabel'] = ic.label_to_str(man.get('label'))
    cur_can_id = ic.get_id(cur_can)
    for canvas_index, man_can in enumerate(ic.manifest_canvases(man),
                                           start=1):
        # exact match; substring matching picks wrong pages for ID schemes
        # like .../page1 vs .../page10
        if ic.get_id(man_can) != cur_can_id.split('#')[0]:
            continue
        try:
            img = ic.canvas_image(man_can)
        except Exception as e:
            log('Could not build image reference for canvas {}. Error {}.'
               .format(ic.get_id(man_can), e.__class__.__name__))
            break
        if img.service_id is None:
            # plain (non-IIIF Image API) image: no info.json to fetch and no
            # way to request a cutout, so point at the image itself
            doc['canvas'] = img.resource_id
        else:
            info_url = '{}/info.json'.format(img.service_id)
            doc['canvas'] = info_url
            try:
                info_dict = get_json(
                    info_url, public_only=is_public_only(info_url))
                if not isinstance(info_dict, dict):
                    raise ValueError('not a JSON object')
            except Exception as e:
                log('Could not get info.json at {}. Error {}.'.format(
                    info_url, e.__class__.__name__))
                info_dict = {}
        doc['canvasId'] = ic.get_id(man_can)
        # CODH Cursor API specific
        doc['canvasCursorIndex'] = man_can.get('cursorIndex', None)
        doc['canvasLabel'] = ic.label_to_str(man_can.get('label'))
        if img.service_id is None:
            doc['canvasThumbnail'] = (ic.canvas_thumbnail(man_can) or
                                      img.resource_id)
        else:
            quality, fmt = ic.info_quality_format(info_dict)
            service_id = ic.get_id(info_dict) or img.service_id
            comp_lvl = get_img_compliance_level(info_dict.get('profile'))
            doc['canvasThumbnail'] = thumbnail_url(service_id, cur_can_id,
                                                   200, 200, comp_lvl,
                                                   man_can, img.version,
                                                   quality, fmt)
        doc['canvasIndex'] = canvas_index
        url_parts = cur_can_id.split('#')
        doc['fragment'] = url_parts[1] if len(url_parts) == 2 else ''
        if metadata_list(cur_can):
            doc['metadata'] = cur_can['metadata']
        break

    return doc


def build_curation_doc(cur, activity, canvas_doc=None, cur_can_idx=None):
    """ Build a document (OrderedDict) with all information necessary to
        display a search result for a Curation.

        If canvas_doc is given, this is assumed to be a sarch result associated
        with Canvas metadata. Otherwise (search result associated with Curation
        top level metadata) the method enhance_top_meta_curation_doc is to be
        used to retroactively add missing information.
    """

    doc = OrderedDict()
    doc['curationUrl'] = cur['@id']
    doc['curationLabel'] = cur.get('label')
    if canvas_doc:
        doc['curationThumbnail'] = canvas_doc['canvasThumbnail']
    else:
        doc['curationThumbnail'] = None
    num_canvases = 0
    for ran in cur.get('selections', []):
        num_canvases += len(ran.get('members', []))
        num_canvases += len(ran.get('canvases', []))
    doc['totalImages'] = num_canvases
    if activity['type'] == 'Update':
        doc['crawledAt'] = activity['endTime']
    else:
        doc['crawledAt'] = datetime.datetime.utcnow().isoformat()
    # - - -
    if canvas_doc:
        canvas_hit = OrderedDict()
        canvas_hit['canvasId'] = canvas_doc['canvasId']
        canvas_hit['fragment'] = canvas_doc['fragment']
        canvas_hit['curationCanvasIndex'] = cur_can_idx + 1
        doc['curationHit'] = None
        doc['canvasHit'] = canvas_hit
    else:
        doc['curationHit'] = True
        doc['canvasHit'] = None

    return doc


def enhance_top_meta_curation_doc(cur_doc, canvas_doc):
    """ Retroactively add missing information to a Curation search result
        associated with Curation top level metadata.
    """

    cur_doc['curationThumbnail'] = canvas_doc['canvasThumbnail']


def build_qualifier_tuple(something):
    """ Given something, build a (<optional_qualifier>, <term>) tuple.

        This function is written to be able to deal with a wide range of
        metadata. This should hold throughout the indexing process. Other parts
        of the code, however, discard metadata that is not a list of dicts with
        a label and value (e.g. the preservation of metadata in result
        documents).
    """

    if type(something) == str:
        # 'foo' → ('', 'foo')
        return ('', something.strip())
    elif type(something) in [tuple, list]:
        # ['foo', 'bar', ...] / ('foo', 'bar', ...) → ('foo', 'bar')
        label = something[0]
        value = something[1]
        if type(label) == str and type(value) == str:
            return (something[0].strip(), something[1].strip())
    elif type(something) == dict:
        label = something.get('label')
        value = something.get('value')
        if (label == '' or label) and (value == '' or value):
            # {'label': 'foo', 'value': 'bar', ...} → ('foo', bar')
            if type(value) == str:
                return (label.strip(), value.strip())
            elif type(value) in [tuple, list]:
                return (label.strip(),
                        ', '.join([x.__repr__() for x in value]))
            else:
                return (label.strip(), value.__repr__())
        else:
            # {'foo': 'bar', ...} → ('foo', bar')
            return (list(something.keys())[0], list(something.values())[0])
    # <?> → ('', <?>.__repr__())
    return ('', '{}'.format(something))


def get_metadata_actor(something):
    """ Try to get actor/agent information from a piece of metadata.
    """

    fail = 'unknown'
    ret = fail
    if type(something) == dict:
        ret = something.get('agent', fail)
    return ret


def merge_iiif_doc_metadata(old_doc, new_doc):
    """ Given two IIIF documents (e.g. Canvases) as dictionaries, merge the
        contents of their `metadata` attribute on the root level.
        This assumes metadata to be a list of dictionaries with `label` and
        `value` keys as recommended in iiif.io/api/presentation/2.1/#metadata.
    """

    old_meta = old_doc.get('metadata', [])
    if type(old_meta) != list:
        old_meta = []
    new_meta = new_doc.get('metadata', [])
    if type(new_meta) != list:
        new_meta = []
    # clean
    result_meta = []
    seen = []
    for meta in old_meta + new_meta:
        if type(meta) != dict:
            continue
        label = meta.get('label')
        value = meta.get('value')
        if not label or not value:
            continue
        if (label, value) not in seen:
            result_meta.append(meta)
            seen.append((label, value))
    # sort
    sort_top_labels = cfg.facet_label_sort_top()
    sort_bottom_labels = cfg.facet_label_sort_bottom()
    top_bin = []
    center_bin = []
    bottom_bin = []
    for meta in result_meta:
        if meta['label'] in sort_top_labels:
            top_bin.append(meta)
        elif meta['label'] in sort_bottom_labels:
            bottom_bin.append(meta)
        else:
            center_bin.append(meta)
    result_meta = top_bin + center_bin + bottom_bin
    # assemble
    result_doc = old_doc
    result_doc['metadata'] = result_meta

    return result_doc


def log(msg):
    """ Write a log message.
    """

    timestamp = str(datetime.datetime.now()).split('.')[0]
    fn = cfg.crawler_log_file()
    # make /dev/stdout usable as log file
    # https://www.bugs.python.org/issue27805
    # side note: stat.S_ISCHR(os.stat(fn).st_mode) doesn't seem to work in an
    #            alpine linux docker container running canvas indexer with
    #            gunicorn although manually executing it on a python shell in
    #            the container works
    if fn == '/dev/stdout':
        mode = 'w'
    else:
        mode = 'a'
    with open(fn, mode) as f:
        f.write('[{}]   {}\n'.format(timestamp, msg))


def index_canvases_in_cur_selection(lo,
                                    cp_map,
                                    activity,
                                    cur,
                                    man,
                                    canvases,
                                    top_entries,
                                    top_cur_doc,
                                    top_state):
    """ Iterate over a list of Canvases in one of the ranges of a Curation, and
        write the resulting index entries into the DB.
    """

    new_canvases = 0
    for cur_can_idx, cur_can_dict in enumerate(canvases):
        log('canvas #{}'.format(cur_can_idx))
        if isinstance(cur_can_dict, str):
            # range members may be plain Canvas URIs
            cur_can_dict = {'@id': cur_can_dict}
        # TODO: mby get read and include man[_can] metadata
        can_doc = build_canvas_doc(man, cur_can_dict)
        if 'canvasId' not in can_doc:
            log('canvas {} not found in manifest {}; skipping'.format(
                ic.get_id(cur_can_dict), can_doc.get('manifestUrl')))
            continue
        # ↓ canvas URIs w/o fragment end with a "#"
        can_uri = '{}#{}'.format(can_doc['canvasId'], can_doc['fragment'])
        can_cur_doc = build_curation_doc(cur, activity, can_doc,
                                     cur_can_idx)
        # Canvas parent map
        # # upward
        if can_uri not in cp_map['upward']:
            cp_map['upward'][can_uri] = []
        if can_cur_doc['curationUrl'] not in cp_map['upward'][can_uri]:
            cp_map['upward'][can_uri].append(can_cur_doc['curationUrl'])
        # # downward
        if can_cur_doc['curationUrl'] not in cp_map['downward']:
            cp_map['downward'][can_cur_doc['curationUrl']] = []
        if can_uri not in cp_map['downward'][can_cur_doc['curationUrl']]:
            cp_map['downward'][can_cur_doc['curationUrl']].append(can_uri)
        # canvas
        if can_uri not in lo['canvas_uri_dict']:
            log('creating new canvas {}'.format(can_uri))
            new_canvases += 1
            can_db = Canvas(canvas_uri=can_uri,
                         json_string=json.dumps(can_doc))
            db.session.add(can_db)
            db.session.flush()
            lo['canvas_uri_dict'][can_uri] = can_db.id
            can_db_id = can_db.id
        else:
            log('using exiting canvas {}'.format(can_uri))
            can_db_id = lo['canvas_uri_dict'][can_uri]
            can_db = db.session.query(Canvas).filter(
                            Canvas.canvas_uri == can_uri).first()
            old_can_dict = json.loads(can_db.json_string)
            merged_doc = merge_iiif_doc_metadata(old_can_dict, cur_can_dict)
            can_db.json_string = json.dumps(merged_doc)
            db.session.add(can_db)
            db.session.flush()
        # still curation metadata
        if top_entries and not top_state['done']:
            # enhance (cur metadata-) cur, once, for every top-level term
            # whose Curation row was created in this call
            log('enhancing curation search result (thumbnail, etc.)')
            enhance_top_meta_curation_doc(top_cur_doc, can_doc)
            for entry in top_entries:
                entry_term, entry_term_db_id, entry_cur_db, entry_actor = entry
                if entry_cur_db is not None:
                    entry_cur_db.json_string = json.dumps(top_cur_doc)
                # can assoc
                tcaa_key = (lo['term_tup_dict'][entry_term],
                            lo['canvas_uri_dict'][can_uri])
                if tcaa_key not in lo['term_can_assoc_list']:
                    log('associating top term {} with  canvas {}'.format(
                        entry_term, can_uri))
                    lo['term_can_assoc_list'].append(tcaa_key)
                    assoc = TermCanvasAssoc(term_id=entry_term_db_id,
                                            canvas_id=can_db_id,
                                            metadata_type='curation',
                                            actor=entry_actor)
                    db.session.add(assoc)
            top_state['done'] = True

        # canvas metadata
        log('going through canvas level metadata')
        for can_md in metadata_list(cur_can_dict) + [cfg.e_term()]:
            can_term = build_qualifier_tuple(can_md)
            if not can_term[1]:
                # don't allow empty values
                continue
            # term
            if can_term not in lo['term_tup_dict']:
                log('creating new term {}'.format(can_term))
                term = Term(term=can_term[1],
                            qualifier=can_term[0])
                db.session.add(term)
                db.session.flush()
                lo['term_tup_dict'][can_term] = term.id
                can_term_id = term.id
            else:
                log('using existing term {}'.format(can_term))
                can_term_id = lo['term_tup_dict'][can_term]
            # can assoc
            tcaa_key = (lo['term_tup_dict'][can_term],
                        lo['canvas_uri_dict'][can_uri])
            can_actor = get_metadata_actor(can_md)
            if tcaa_key not in lo['term_can_assoc_list']:
                log(('creating new association between {} and {}'
                    ).format(can_term, can_uri))
                assoc = TermCanvasAssoc(term_id=can_term_id,
                                        canvas_id=can_db_id,
                                        metadata_type='canvas',
                                        actor=can_actor)
                db.session.add(assoc)
                lo['term_can_assoc_list'].append(tcaa_key)
            # cur
            can_cur_uri = '{}{}{}'.format(can_cur_doc['curationUrl'],
                                          can_term[1],
                                          'canvas')
            if can_cur_uri not in lo['curation_uri_dict']:
                log('creating new canvas hit curation {}'.format(can_cur_uri))
                can_cur_db = Curation(curation_uri=can_cur_uri,
                                      json_string=json.dumps(can_cur_doc))
                db.session.add(can_cur_db)
                db.session.flush()
                lo['curation_uri_dict'][can_cur_uri] = can_cur_db.id
                can_cur_id = can_cur_db.id
            else:
                log(('using existing canvas hit curation {}'
                    ).format(can_cur_uri))
                can_cur_id = lo['curation_uri_dict'][can_cur_uri]
            # cur assoc
            tcua_key = (lo['term_tup_dict'][can_term],
                        lo['curation_uri_dict'][can_cur_uri])
            can_actor = get_metadata_actor(can_md)
            if tcua_key not in lo['term_cur_assoc_list']:
                log(('creating new association between {} and {}'
                    ).format(can_term, can_cur_uri))
                assoc = TermCurationAssoc(term_id=can_term_id,
                                          curation_id=can_cur_id,
                                          metadata_type='curation',
                                          actor=can_actor)
                db.session.add(assoc)
                lo['term_cur_assoc_list'].append(tcua_key)
    return new_canvases


def same_document(uri_a, uri_b):
    """ Compare document URIs, ignoring http/https and a trailing slash. """

    if not isinstance(uri_a, str) or not isinstance(uri_b, str):
        return False
    return (uri_a.split('://', 1)[-1].rstrip('/') ==
            uri_b.split('://', 1)[-1].rstrip('/'))


def fetch_curation(activity):
    """ Retrieve the curation an activity is about and all Manifests it uses.

        Returns (curation, {manifest URI: manifest}, [missing manifest URIs]).
        Raises CurationUnavailable if the curation itself is not usable.
    """

    cur_uri = get_attrib_uri(activity, 'object')
    log('retrieving curation {}'.format(cur_uri))
    cur_dict = get_referenced(activity, 'object')
    if not isinstance(cur_dict, dict):
        raise CurationUnavailable('could not be retrieved')
    if not same_document(cur_uri, cur_dict.get('@id')):
        # would be indexed under (and could pose as) a different curation
        raise CurationUnavailable('has a different @id: {}'.format(
            cur_dict.get('@id')))
    manifests = {}
    missing = []
    for ran in cur_dict.get('selections') or []:
        man_uri = get_attrib_uri(ran, 'within')
        if not man_uri or man_uri in manifests or man_uri in missing:
            continue
        man = get_referenced(ran, 'within')
        if isinstance(man, dict):
            manifests[man_uri] = man
        else:
            missing.append(man_uri)
    return cur_dict, manifests, missing


def process_curation_create(lo, cp_map, activity, cur_dict, manifests):
    """ Process a create activity that has a cr:Curation as its object.
    """

    new_canvases = 0
    top_cur_doc = build_curation_doc(cur_dict, activity)
    top_entries = []
    log('going through top level metadata')
    # curation metadata
    for cur_md in metadata_list(cur_dict) + [cfg.e_term()]:
        top_term = build_qualifier_tuple(cur_md)
        if not top_term[1]:
            # don't allow empty values
            continue
        # term
        if top_term not in lo['term_tup_dict']:
            log('creating term {}'.format(top_term))
            term = Term(term=top_term[1], qualifier=top_term[0])
            db.session.add(term)
            db.session.flush()
            lo['term_tup_dict'][top_term] = term.id
            top_term_db_id = term.id
        else:
            log('using existing term {}'.format(top_term))
            top_term_db_id = lo['term_tup_dict'][top_term]
        # cur
        top_cur_uri = top_cur_doc['curationUrl']+top_term[1]+'curation'
        if top_cur_uri not in lo['curation_uri_dict']:
            # new
            log('creating curation {}'.format(top_cur_uri))
            top_cur_db = Curation(curation_uri=top_cur_uri,
                                  json_string=json.dumps(top_cur_doc))
            db.session.add(top_cur_db)
            db.session.flush()
            lo['curation_uri_dict'][top_cur_uri] = top_cur_db.id
            top_cur_db_id = top_cur_db.id
        else:
            # existing
            log('using existing curation {}'.format(top_cur_uri))
            top_cur_db_id = lo['curation_uri_dict'][top_cur_uri]
            top_cur_db = None
        # cur assoc
        tcua_key = (lo['term_tup_dict'][top_term],
                    lo['curation_uri_dict'][top_cur_uri])
        top_actor = get_metadata_actor(cur_md)
        if tcua_key not in lo['term_cur_assoc_list']:
            log(('creating new association between {} and {}'
                ).format(top_term, top_cur_uri))
            assoc = TermCurationAssoc(term_id=top_term_db_id,
                                      curation_id=top_cur_db_id,
                                      metadata_type='curation',
                                      actor=top_actor)
            db.session.add(assoc)
            db.session.flush()
            lo['term_cur_assoc_list'].append(tcua_key)
        # one entry per top-level term (including the e_term); top_cur_db is
        # None when the Curation row already existed (lookup hit), in which
        # case that row must not be re-written below
        top_entries.append((top_term, top_term_db_id, top_cur_db, top_actor))

    top_state = {'done': False}
    log('entering ranges')
    for ran in cur_dict.get('selections') or []:
        man = manifests.get(get_attrib_uri(ran, 'within'))
        if man is None:
            # if the manifest can not be accessed, skip this range
            continue
        todo = len(ran.get('members', []) + ran.get('canvases', []))
        log('processing {} canvases'.format(todo))

        canvases = ran.get('members', []) + ran.get('canvases', [])
        new_canvases += index_canvases_in_cur_selection(lo,
                                                cp_map,
                                                activity,
                                                cur_dict,
                                                man,
                                                canvases,
                                                top_entries,
                                                top_cur_doc,
                                                top_state)
        log('done')
    return new_canvases


def process_curation_delete(cp_map, activity):
    """ Process a delete activity that has a cr:Curation as its object.
    """

    log(('deletion triggered through activity {}').format(activity['id']))
    # delete Curation
    cur_uri = get_attrib_uri(activity, 'object')
    to_del = db.session.query(Curation).filter(
                Curation.curation_uri.ilike('%{}%'.format(cur_uri))
                ).all()
    if len(to_del) == 0:
        log('nothing to delete')
    for cur_db in to_del:
        log(('deleting curation record {} and all term associations belonging'
             'to it').format(cur_db.curation_uri))
        db.session.query(TermCurationAssoc).filter(
                TermCurationAssoc.curation_id == cur_db.id
                ).delete()
        db.session.query(Curation).filter(
                Curation.id == cur_db.id
                ).delete()

    # delete orphaned Canvases if configured
    if not cfg.allow_orphan_canvases() and \
            cur_uri in cp_map['downward']:
        to_del_uris = list(cp_map['downward'][cur_uri])  # copy
        for can_uri in to_del_uris:
            try:
                cp_map['upward'][can_uri].remove(cur_uri)
                cp_map['downward'][cur_uri].remove(can_uri)
            except (KeyError, ValueError):
                log(('tried to delete parent entry {} for canvas {} but co'
                     'uld not find it in the canvas parent map'
                     ).format(cur_uri, can_uri))
            if len(cp_map['upward'].get(can_uri, [])) == 0:
                log(('deleting canvas record {} and all term associations belo'
                     'nging to it because it was orphaned').format(can_uri))
                can_db = db.session.query(Canvas).filter(
                            Canvas.canvas_uri == can_uri
                            ).first()
                if can_db is None:
                    continue
                db.session.query(TermCanvasAssoc).filter(
                        TermCanvasAssoc.canvas_id == can_db.id
                        ).delete()
                db.session.query(Canvas).filter(
                        Canvas.id == can_db.id
                        ).delete()
            else:
                log(('record {} still has {} parent(s) left. not deleting'
                    ).format(can_uri, len(cp_map['upward'][can_uri])))


def get_lookup_dict():
    """ Create a dictionary for records already indexed. This is used during
        crawling to see if a record for a given identifier (e.g. the label +
        value for a metadata entry) already exists, and if so, provide the DB
        ID it was given to create new associations (e.g. with Canvases).
    """

    log('building lookup dictionaries of existing recrods')
    # build lookup dictionaries of existing recrods
    term_tup_dict = {}
    terms = db.session.query(Term).all()
    if terms:
        for term in terms:
            term_tup_dict[(term.qualifier, term.term)] = term.id
    canvas_uri_dict = {}
    cans = db.session.query(Canvas).all()
    if cans:
        for can in cans:
            canvas_uri_dict[can.canvas_uri] = can.id
    curation_uri_dict = {}
    curs = db.session.query(Curation).all()
    if curs:
        for cur in curs:
            curation_uri_dict[cur.curation_uri] = cur.id
    log('building lookup lists of existing associations')
    # build lookup lists of existing associations
    term_can_assoc_list = []
    tcaas = db.session.query(TermCanvasAssoc).all()
    if tcaas:
        for tcaa in tcaas:
            term_can_assoc_list.append((tcaa.term_id, tcaa.canvas_id))
    term_cur_assoc_list = []
    tcuas = db.session.query(TermCurationAssoc).all()
    if tcuas:
        for tcua in tcuas:
            term_cur_assoc_list.append((tcua.term_id, tcua.curation_id))
    lo = {}
    lo['term_tup_dict'] = term_tup_dict
    lo['canvas_uri_dict'] = canvas_uri_dict
    lo['curation_uri_dict'] = curation_uri_dict
    lo['term_can_assoc_list'] = term_can_assoc_list
    lo['term_cur_assoc_list'] = term_cur_assoc_list
    return lo


def restore_parents(cp_map, cur_uri, canvases):
    """ Undo changes to a curation's entries in the canvas parent map.
        canvases is its former list of canvases, None if it had no entry.
    """

    for can_uri in cp_map['downward'].pop(cur_uri, []):
        parents = cp_map['upward'].get(can_uri, [])
        if cur_uri in parents:
            parents.remove(cur_uri)
    if canvases is not None:
        cp_map['downward'][cur_uri] = canvases
        for can_uri in canvases:
            parents = cp_map['upward'].setdefault(can_uri, [])
            if cur_uri not in parents:
                parents.append(cur_uri)


def index_activity(lo, cp_map, activity, fetched=None, reindex=False):
    """ Apply one Create/Update/Delete activity to the index, completely or
        (if it raises) not at all: a curation that can't be retrieved or
        processed keeps its present index entries.

        Returns (number of new canvases, [missing manifest URIs]).
    """

    missing = []
    new_canvases = 0
    if activity['type'] != 'Delete':
        cur_dict, manifests, missing = fetched or fetch_curation(activity)
    cur_uri = get_attrib_uri(activity, 'object')
    old_canvases = cp_map['downward'].get(cur_uri)
    if old_canvases is not None:
        old_canvases = list(old_canvases)
    try:
        if reindex or activity['type'] in ['Update', 'Delete']:
            process_curation_delete(cp_map, activity)
            lo.clear()
            lo.update(get_lookup_dict())
        if activity['type'] != 'Delete':
            new_canvases = process_curation_create(lo, cp_map, activity,
                                                   cur_dict, manifests)
        db.session.commit()
    except Exception:
        db.session.rollback()
        restore_parents(cp_map, cur_uri, old_canvases)
        lo.clear()
        lo.update(get_lookup_dict())
        raise
    return new_canvases, missing


def set_pending(activity, missing=None, error=None):
    """ Remember to retry a curation in later crawls, or (without missing
        Manifests or an error) forget about it.
    """

    cur_uri = get_attrib_uri(activity, 'object')
    db.session.query(PendingCuration).filter(
        PendingCuration.curation_uri == cur_uri).delete()
    if missing or error:
        log('will retry curation {} in later crawls: {}'.format(
            cur_uri, error or 'missing Manifests {}'.format(missing)))
        db.session.add(PendingCuration(
            curation_uri=cur_uri, activity_json=json.dumps(activity),
            missing_json=json.dumps(missing or []), attempts=0))
    db.session.commit()


def retry_pending(lo, cp_map, skip_ids):
    """ Try curations again that failed (entirely or partly) in an earlier
        crawl. Returns True if the index changed.
    """

    changed = False
    todo = [(p.id, p.activity_json, p.missing_json)
            for p in db.session.query(PendingCuration).all()
            if p.id not in skip_ids]
    for row_id, activity_json, missing_json in todo:
        activity = json.loads(activity_json)
        cur_uri = get_attrib_uri(activity, 'object')
        log('retrying curation {}'.format(cur_uri))
        try:
            fetched = fetch_curation(activity)
            missing = fetched[2]
            if not missing or missing != json.loads(missing_json):
                index_activity(lo, cp_map, activity, fetched, reindex=True)
                changed = True
            if not missing:
                set_pending(activity)
                continue
            missing_json = json.dumps(missing)
        except Exception as e:
            log('curation {} failed again. Error {}: {}.'.format(
                cur_uri, e.__class__.__name__, e))
        row = db.session.get(PendingCuration, row_id)
        row.missing_json = missing_json
        row.attempts += 1
        if row.attempts >= MAX_ATTEMPTS:
            log('giving up on curation {} until its next update'.format(
                cur_uri))
            db.session.delete(row)
        db.session.commit()
    return changed


def store_facet_list():
    log('generating facet list')
    facet_list = build_facet_list()
    log('persisting facet list')
    db_entry = db.session.query(FacetList).first()
    if not db_entry:
        db_entry = FacetList(json_string=json.dumps(facet_list))
    else:
        db_entry.json_string = json.dumps(facet_list)
    db.session.add(db_entry)
    db.session.commit()


def crawl_single(lo, cp_map, as_source):
    """ Crawl, given a URL to an Activity Stream
    """

    log('retrieving Activity Stream')
    # Taken before reading the stream: anything published while we crawl is
    # newer than this and gets picked up next time.
    crawl_started = datetime.datetime.utcnow()
    try:
        as_oc = get_json(as_source, public_only=False)
    except Exception as e:
        msg = 'Could not access Activity Stream. ({})'.format(e)
        log(msg)
        print(msg)
        return
    log('start iterating over Activity Stream pages')
    as_ocp = get_referenced(as_oc, 'last', public_only=False)
    if not isinstance(as_ocp, dict):
        log('Could not retrieve the last Activity Stream page for {}; '
            'stopping crawl for this source.'.format(as_source))
        return
    last_crawl = db.session.query(CrawlLog).order_by(desc(CrawlLog.log_id)
                                                    ).first()
    new_canvases = 0
    new_activity = False
    # NOTE: seen_activity_objs is used to prevent processing obsolete
    #       activities. Since we go through the Activity Stream backwards, we
    #       only process the most recent Activity per IIIF doc.
    #       (Not doing so might lead to for example trying to process a Create
    #       for a document for which a Delete was processed just before.)
    seen_activity_objs = []
    # for all AS pages
    while True:
        # for all AC items
        log('going through AS page {}'.format(as_ocp['id']))
        for activity in as_ocp['orderedItems']:
            log('going through {} item {}'.format(activity['type'],
                                                  activity['id']))
            activity_end_time = dateutil.parser.parse(activity['endTime'])
            if last_crawl:
                last_crawl_time = dateutil.parser.parse(last_crawl.datetime)
            else:
                zero_timestamp = datetime.datetime.fromtimestamp(0)
                last_crawl_time = zero_timestamp.isoformat()
            # if we haven't seen it yet and it's about a Curation
            if (not last_crawl or activity_end_time > last_crawl_time) and \
                    activity['object']['@type'] == 'cr:Curation' and \
                    activity['object'] not in seen_activity_objs:
                new_activity = True
                if activity['type'] in ['Create', 'Update', 'Delete']:
                    try:
                        added, missing = index_activity(lo, cp_map, activity)
                        new_canvases += added
                        set_pending(activity, missing=missing)
                    except Exception as e:
                        # one bad curation must not keep others from being
                        # indexed
                        log('Could not index curation {}. Error {}: {}.'
                            .format(get_attrib_uri(activity, 'object'),
                                    e.__class__.__name__, e))
                        set_pending(activity, error=str(e) or
                                    e.__class__.__name__)
                seen_activity_objs.append(activity['object'])
            else:
                log('skipping')

        if not as_ocp.get('prev', False):
            break
        as_ocp = get_referenced(as_ocp, 'prev', public_only=False)
        if not isinstance(as_ocp, dict):
            log('Could not retrieve a previous Activity Stream page for {}; '
                'stopping crawl for this source.'.format(as_source))
            return

    # persist crawl log
    crawl_log = CrawlLog(new_canvases=new_canvases,
                         datetime=crawl_started.isoformat())
    db.session.add(crawl_log)
    db.session.commit()
    if new_activity:
        # call bots (if configured)
        post_bot_jobs()
        store_facet_list()
    else:
        log('no changes. skipping generation of facet list')

    log('- - - - - - - - - - END - - - - - - - - - -')


def post_bot_jobs():
    # trigger job post to bost (in case new Canvases were craweld)
    for bot_url in cfg.bot_urls():
        post_url = '{}{}'.format(bot_url, '/job')
        callback_url = '{}{}'.format(cfg.serv_url(), '/callback')

        return_code = post_job(post_url, callback_url)
        #  1 = success
        #  0 = nothing to do
        # -1 = bot still busy
        # -2 = something went wrong
        log('posted job to "{}"'.format(post_url))
        if return_code == 1:
            log('success')
        elif return_code == 0:
            log('nothing to do')
        elif return_code == -1:
            log('bot is still busy')
        elif return_code == -2:
            log('failed for unknown reason')
        else:
            log('something went horribly wrong')


def crawl():
    """ Crawl all Activity Streams set in the config.

        This function does not run inside the normal Canvas Indexer app context
        (because it is not triggered by a web request) and "therefore" looks a
        bit messy, has imports inside it, etc.
    """

    from flask import Flask
    app = Flask(__name__)
    with app.app_context():
        cfg = Cfg()
        app.config['SQLALCHEMY_DATABASE_URI'] = cfg.db_uri()
        app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True}

        db.init_app(app)
        create_tables(cfg.db_uri())
        # Two crawls at once (gunicorn workers each have a scheduler) would
        # index the same curations twice.
        with index_lock('crawl', cfg.db_uri(), blocking=False) as acquired:
            if not acquired:
                log('another crawl is running; skipping this one')
                return
            _crawl_all(cfg)


def _crawl_all(cfg):
    log('- - - - - - - - - - START - - - - - - - - - -')
    reset_host_failures()
    # prepare DB ID lookup structures
    lo = get_lookup_dict()

    # prepare Canvas parent map
    cp_map_db = db.session.query(CanvasParentMap).first()
    if cp_map_db:
        cp_map = json.loads(cp_map_db.json_string)
    else:
        cp_map = {'upward': {}, 'downward': {}}
        cp_map_db = CanvasParentMap(json_string=json.dumps(cp_map))

    try:
        old_pending = {p.id: p.curation_uri
                       for p in db.session.query(PendingCuration).all()}
        for as_source in cfg.as_sources():
            crawl_single(lo, cp_map, as_source)
        new_ids = {p.id for p in db.session.query(PendingCuration).all()
                   if old_pending.get(p.id) != p.curation_uri}
        if retry_pending(lo, cp_map, skip_ids=new_ids):
            store_facet_list()
    finally:
        # Curations are committed one by one, so the parent map has to be
        # stored even if the crawl ends early.
        db.session.rollback()
        cp_map_db.json_string = json.dumps(cp_map)
        db.session.add(cp_map_db)
        db.session.commit()

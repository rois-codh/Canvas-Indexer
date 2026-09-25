import copy
import re

import responses

from conftest import load

CUR3 = 'https://example.org/jk/api/cur-p3'
CUR2 = 'https://example.org/jk/api/cur-p2'
CUR3W = 'https://example.org/jk/api/cur-p3w'
MAN3 = 'https://example.org/iiif/p3/manifest.json'


def _canvas(ci, where):
    return ci.api(select='canvas', **{'from': 'canvas'}, where=where)


def test_p3_level2_canvas(ci):
    ci.crawl([[('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['manifestUrl'] == MAN3
    assert r['manifestLabel'] == 'テスト資料'
    assert r['canvasId'] == 'https://example.org/iiif/p3/canvas/1'
    assert r['canvasLabel'] == 'p. 1'
    assert r['canvasIndex'] == 1
    assert r['canvas'] == 'https://example.org/iiif/image3/img1/info.json'
    assert r['canvasThumbnail'] == ('https://example.org/iiif/image3/img1/'
                                    '100,200,300,400/!200,200/0/default.jpg')


def test_p3_level0_uses_canvas_thumbnail_string(ci):
    ci.crawl([[('Create', CUR3)]])
    r = _canvas(ci, 'hand')['results'][0]
    assert r['canvasThumbnail'] == 'https://example.org/iiif/p3/thumbs/2.jpg'


def test_p3_info_json_unreachable_still_builds_thumbnail(ci):
    ci.crawl([[('Create', CUR3)]])
    r = _canvas(ci, 'foot')['results'][0]
    assert r['canvasLabel'] == 'p. 3'
    assert r['canvasThumbnail'] == ('https://example.org/iiif/image3/img3/'
                                    '10,10,50,50/!200,200/0/default.jpg')


def test_within_p3_style_object(ci):
    ci.crawl([[('Create', CUR3W)]])
    r = _canvas(ci, 'eye')['results'][0]
    assert r['manifestUrl'] == MAN3


def test_mixed_p2_and_p3(ci):
    ci.crawl([[('Create', CUR2), ('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 2
    assert {r['manifestUrl'] for r in res['results']} == {
        'https://example.org/iiif/p2/manifest.json', MAN3}
    curs = ci.api(select='curation', where='face')
    assert {r['curationUrl'] for r in curs['results']} == {CUR2, CUR3}


def test_output_curation_from_p3_has_string_labels(ci):
    ci.crawl([[('Create', CUR3)]])
    cur = ci.api(select='canvas', **{'from': 'canvas'}, where='face',
                 output='curation')
    sel = cur['selections'][0]
    assert sel['within']['@id'] == MAN3
    assert sel['within']['label'] == 'テスト資料'
    assert sel['members'][0]['label'] == 'p. 1'


def test_p2_level0_dict_thumbnail_is_string():
    from canvasindexer.crawler.crawler import thumbnail_url
    url = thumbnail_url('https://s/i', 'https://c/1#xywh=1,2,3,4', 200, 200,
                        0, {'thumbnail': {'@id': 'https://t/1.jpg'}}, 2)
    assert url == 'https://t/1.jpg'


def test_crawl_survives_malformed_canvas(ci):
    # canvas/1 (referenced by the 'face' member) is malformed: no painting
    # AnnotationPage/Annotation to read an image from. A crawl must not
    # abort (and thus fail to write a CrawlLog row) just because one
    # Manifest has one bad Canvas; it should skip that Canvas and keep
    # indexing the others.
    man = copy.deepcopy(load('iiif/manifest_p3.json'))
    man['items'][0]['items'] = []
    ci.rsps.upsert(responses.GET, MAN3, json=man)
    ci.crawl([[('Create', CUR3)]])
    assert _canvas(ci, 'face')['total'] == 0
    assert _canvas(ci, 'hand')['total'] == 1


def test_static_image_without_service_uses_image_url(ci):
    # A non-IIIF image body (plain JPEG, no Image API service) must not be
    # path-split into a bogus service base like "https:".
    static = 'https://example.org/images/p1.jpg'
    man = copy.deepcopy(load('iiif/manifest_p3.json'))
    body = man['items'][0]['items'][0]['items'][0]['body']
    body['id'] = static
    del body['service']
    ci.rsps.upsert(responses.GET, MAN3, json=man)
    ci.crawl([[('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['canvasThumbnail'] == static
    assert r['canvas'] == static
    # no mis-split "https:/<region>/..." or "https:/info.json"
    for key in ('canvasThumbnail', 'canvas'):
        assert not re.match(r'^https:/[^/]', r[key]), r[key]
    assert r['canvasId'] == 'https://example.org/iiif/p3/canvas/1'
    assert r['canvasLabel'] == 'p. 1'
    assert r['canvasIndex'] == 1
    assert r['fragment'] == 'xywh=100,200,300,400'


def test_static_image_without_service_prefers_canvas_thumbnail(ci):
    man = copy.deepcopy(load('iiif/manifest_p3.json'))
    body = man['items'][1]['items'][0]['items'][0]['body']
    body['id'] = 'https://example.org/images/p2.jpg'
    body.pop('service', None)
    ci.rsps.upsert(responses.GET, MAN3, json=man)
    ci.crawl([[('Create', CUR3)]])
    r = _canvas(ci, 'hand')['results'][0]
    assert r['canvasThumbnail'] == 'https://example.org/iiif/p3/thumbs/2.jpg'
    assert r['canvas'] == 'https://example.org/images/p2.jpg'


def test_string_canvas_members_are_indexed(ci):
    # Range members may be given as plain URI strings.
    cur = copy.deepcopy(load('curations/cur_p3.json'))
    sel = cur['selections'][0]
    sel['canvases'] = ['https://example.org/iiif/p3/canvas/2#xywh=1,2,3,4']
    ci.rsps.upsert(responses.GET, CUR3, json=cur)
    ci.crawl([[('Create', CUR3)]])
    from canvasindexer.models import Canvas, CrawlLog, db
    with ci.app.app_context():
        uris = {c.canvas_uri for c in db.session.query(Canvas)}
        assert db.session.query(CrawlLog).count() == 1
    assert 'https://example.org/iiif/p3/canvas/2#xywh=1,2,3,4' in uris
    assert _canvas(ci, 'face')['total'] == 1

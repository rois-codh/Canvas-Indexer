""" Read IIIF Presentation 2 and 3 resources into one internal shape.

    Only reading is handled here; Curations themselves stay P2-shaped.
"""

import re
from collections import namedtuple

LABEL_LANG_PREFERENCE = ['none', 'ja', 'en']

ImageRef = namedtuple('ImageRef', 'service_id version resource_id')

_P2_LEVEL = re.compile(r'level([0-2])\.json$')
_STANFORD_LEVEL = re.compile(r'#level([0-2])$')
_P3_LEVEL = re.compile(r'^level([0-2])$')
# {base}/{region}/{size}/{rotation}/{quality}.{format} (Image API request)
_IMAGE_REQUEST = re.compile(
    r'^(.+)/[^/]+/[^/]+/!?\d+(\.\d+)?/[^/]+\.[a-z0-9]+$')


def get_id(obj):
    """ Return the identifier of a string, {'id'}, {'@id'} or a list thereof
        (first element).
    """
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        return get_id(obj[0]) if obj else None
    if isinstance(obj, dict):
        return obj.get('id') or obj.get('@id')
    return None


def label_to_str(label):
    """ P2 string / P2 value-object list / P3 language map -> plain string.
    """
    if label is None or isinstance(label, str):
        return label
    if isinstance(label, list):
        parts = [label_to_str(x) for x in label]
        return ', '.join(p for p in parts if p)
    if isinstance(label, dict):
        if '@value' in label:
            return label['@value']
        keys = [k for k in LABEL_LANG_PREFERENCE if label.get(k)]
        keys += [k for k in label if k not in keys and label.get(k)]
        if keys:
            vals = label[keys[0]]
            if isinstance(vals, list):
                return ', '.join(str(v) for v in vals)
            return str(vals)
        return None
    return str(label)


def manifest_canvases(manifest):
    if isinstance(manifest.get('items'), list):
        return manifest['items']
    canvases = []
    for seq in manifest.get('sequences', []):
        canvases.extend(seq.get('canvases', []))
    return canvases


def _service_version(service):
    stype = service.get('type') or service.get('@type') or ''
    context = service.get('@context') or ''
    if stype == 'ImageService3' or 'image/3' in str(context):
        return 3
    return 2


def _service_text(s):
    return ' '.join(str(s.get(k, '')) for k in
                    ('type', '@type', 'profile', '@context'))


def _looks_like_image_service(s):
    stype = s.get('type') or s.get('@type') or ''
    text = _service_text(s)
    return bool(
        stype.startswith('ImageService') or
        'iiif.io/api/image' in text or
        'library.stanford.edu/iiif/image-api' in text or
        _P3_LEVEL.match(str(s.get('profile', ''))))


def _looks_like_non_image_service(s):
    text = _service_text(s).lower()
    return 'auth' in text or 'search' in text


def _first_image_service(services):
    if isinstance(services, dict):
        services = [services]
    candidates = [s for s in services or []
                 if isinstance(s, dict) and get_id(s)]
    for s in candidates:
        if _looks_like_image_service(s):
            return s
    # No service clearly identifies as an Image API service (e.g. a bare
    # {'@id': ...} with no type/profile/@context). Fall back to the first
    # candidate that doesn't look like an auth/search service, rather than
    # giving up and mis-splitting the resource path.
    for s in candidates:
        if not _looks_like_non_image_service(s):
            return s
    return None


def _unwrap_p3_body(body):
    """ Reduce a P3 painting body (list, Choice, SpecificResource or any
        nesting thereof) to the underlying content resource.
    """
    for _ in range(10):  # guard against pathological nesting
        if isinstance(body, list):
            body = body[0]
        elif isinstance(body, dict) and body.get('type') == 'Choice':
            body = body['items'][0]
        elif isinstance(body, dict) and \
                body.get('type') == 'SpecificResource' and 'source' in body:
            body = body['source']
        else:
            break
    if isinstance(body, str):
        body = {'id': body}
    return body


def canvas_image(canvas):
    """ Return an ImageRef for the Canvas' first painting image.

        service_id is None if the image has no Image API service and its URL
        is not shaped like an Image API request (i.e. a plain static image).
    """
    if 'images' in canvas:  # P2
        resource = canvas['images'][0]['resource']
        default_version = 2
    else:  # P3
        resource = _unwrap_p3_body(canvas['items'][0]['items'][0]['body'])
        default_version = 3
    resource_id = get_id(resource)
    service = _first_image_service(resource.get('service'))
    if service:
        return ImageRef(get_id(service), _service_version(service),
                        resource_id)
    # {scheme}://{server}{/prefix}/{identifier}/{region}/{size}/{rot}/{q}.{f}
    m = _IMAGE_REQUEST.match(resource_id or '')
    return ImageRef(m.group(1) if m else None, default_version, resource_id)


def compliance_level(profile):
    candidates = profile if isinstance(profile, list) else [profile]
    for p in candidates:
        if not isinstance(p, str):
            continue
        for patt in (_P2_LEVEL, _STANFORD_LEVEL, _P3_LEVEL):
            m = patt.search(p)
            if m:
                return int(m.group(1))
    return -1


def canvas_thumbnail(canvas):
    return get_id(canvas.get('thumbnail'))


def info_quality_format(info):
    # Only the top-level `qualities` (Image API 3) is read here. Image API
    # 2's `profile[1].qualities` lists *additional* qualities on top of the
    # implied `default`, not a replacement for it, so it must not be merged
    # in and preferred over `default`.
    qualities = [q for q in info.get('qualities', []) if isinstance(q, str)]
    if 'default' in qualities or not qualities:
        quality = 'default'
    elif 'native' in qualities:
        quality = 'native'
    else:
        quality = qualities[0]
    formats = [f for f in info.get('formats', []) if isinstance(f, str)]
    if 'jpg' in formats or not formats:
        fmt = 'jpg'
    else:
        fmt = formats[0]
    return quality, fmt


def image_url(service_id, region, size, quality='default', fmt='jpg'):
    return '{}/{}/{}/0/{}.{}'.format(service_id, region, size, quality, fmt)


def full_size(version):
    return 'max' if version == 3 else 'full'

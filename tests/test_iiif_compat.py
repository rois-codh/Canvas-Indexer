from conftest import load
from canvasindexer.crawler import iiif_compat as ic


def test_get_id():
    assert ic.get_id('u') == 'u'
    assert ic.get_id({'@id': 'a'}) == 'a'
    assert ic.get_id({'id': 'b'}) == 'b'
    assert ic.get_id([{'id': 'c'}]) == 'c'
    assert ic.get_id(None) is None


def test_label_to_str():
    assert ic.label_to_str('x') == 'x'
    assert ic.label_to_str({'none': ['n'], 'ja': ['j']}) == 'n'
    assert ic.label_to_str({'en': ['e'], 'ja': ['j']}) == 'j'
    assert ic.label_to_str({'fr': ['a', 'b']}) == 'a, b'
    assert ic.label_to_str([{'@value': 'v', '@language': 'en'}]) == 'v'
    assert ic.label_to_str(None) is None


def test_manifest_canvases_p2_p3():
    assert [c['@id'] for c in ic.manifest_canvases(load('iiif/manifest_p2.json'))] == [
        'https://example.org/iiif/p2/canvas/1', 'https://example.org/iiif/p2/canvas/2']
    assert len(ic.manifest_canvases(load('iiif/manifest_p3.json'))) == 3


def test_canvas_image_p2():
    can = ic.manifest_canvases(load('iiif/manifest_p2.json'))[0]
    assert ic.canvas_image(can) == ic.ImageRef(
        'https://example.org/iiif/image2/img1', 2,
        'https://example.org/iiif/image2/img1/full/full/0/default.jpg')


def test_canvas_image_p3():
    can = ic.manifest_canvases(load('iiif/manifest_p3.json'))[0]
    assert ic.canvas_image(can) == ic.ImageRef(
        'https://example.org/iiif/image3/img1', 3,
        'https://example.org/iiif/image3/img1/full/max/0/default.jpg')


def test_canvas_image_without_service_falls_back_to_resource_path():
    can = {'id': 'c', 'type': 'Canvas', 'items': [{'type': 'AnnotationPage', 'items': [
        {'type': 'Annotation', 'body': {'id': 'https://h/iiif/x/full/max/0/default.jpg', 'type': 'Image'}}]}]}
    ref = ic.canvas_image(can)
    assert ref.service_id == 'https://h/iiif/x'
    assert ref.version == 3


def test_compliance_level():
    assert ic.compliance_level('http://iiif.io/api/image/2/level1.json') == 1
    assert ic.compliance_level(['http://iiif.io/api/image/2/level2.json', {}]) == 2
    assert ic.compliance_level('level0') == 0
    assert ic.compliance_level('http://library.stanford.edu/iiif/image-api/compliance.html#level1') == 1
    assert ic.compliance_level(None) == -1


def test_canvas_thumbnail():
    assert ic.canvas_thumbnail({'thumbnail': 'u'}) == 'u'
    assert ic.canvas_thumbnail({'thumbnail': {'@id': 'u2'}}) == 'u2'
    assert ic.canvas_thumbnail({'thumbnail': [{'id': 'u3'}]}) == 'u3'
    assert ic.canvas_thumbnail({}) is None


def test_info_quality_format():
    assert ic.info_quality_format(load('iiif/info_image3_img1.json')) == ('default', 'jpg')
    assert ic.info_quality_format({'qualities': ['native']}) == ('native', 'jpg')
    assert ic.info_quality_format({'extraFormats': ['webp']}) == ('default', 'jpg')
    assert ic.info_quality_format({'formats': ['png']}) == ('default', 'png')


def test_info_quality_format_ignores_p2_profile_extra_qualities():
    # Image API 2's `profile[1].qualities` lists ADDITIONAL qualities beyond
    # the implied `default`; it must not override the top-level default.
    assert ic.info_quality_format({'profile': [
        'http://iiif.io/api/image/2/level2.json',
        {'qualities': ['gray', 'bitonal']}]}) == ('default', 'jpg')
    assert ic.info_quality_format({'profile': [
        'http://iiif.io/api/image/2/level2.json',
        {'qualities': ['native', 'color', 'gray', 'bitonal']}]}
        ) == ('default', 'jpg')
    # top-level qualities is still respected
    assert ic.info_quality_format({'qualities': ['native']}) == ('native', 'jpg')


def test_info_quality_format_ignores_non_string_quality_entries():
    # odd info.json: qualities is a list of dicts rather than strings; must
    # not return a non-string quality, and must fall back to 'default'.
    assert ic.info_quality_format({'qualities': [{'foo': 'bar'}]}) == (
        'default', 'jpg')
    assert ic.info_quality_format(
        {'qualities': [{'foo': 'bar'}, 'native']}) == ('native', 'jpg')


def test_info_quality_format_ignores_non_string_format_entries():
    # odd info.json: formats is a list of non-strings (e.g. numbers); must
    # not return a non-string format, and must fall back to 'jpg'.
    assert ic.info_quality_format({'formats': [123]}) == ('default', 'jpg')
    assert ic.info_quality_format({'formats': [123, 'png']}) == (
        'default', 'png')


def test_canvas_image_p2_image_api_1_1_service():
    # a resource @id that does not follow the {id}/{region}/{size}/{rot}/
    # {q}.{f} pattern must not silently produce an empty service_id when the
    # service is a recognisable (if older) IIIF Image API service.
    can = {'@id': 'c', 'images': [{'resource': {
        '@id': 'https://s/img.jpg',
        'service': {
            '@context': 'http://library.stanford.edu/iiif/image-api/1.1/context.json',
            '@id': 'https://s/iiif/img',
            'profile': 'http://library.stanford.edu/iiif/image-api/1.1/compliance.html#level1'}}}]}
    ref = ic.canvas_image(can)
    assert ref.service_id == 'https://s/iiif/img'
    assert ref.version == 2


def test_canvas_image_p2_bare_id_service():
    can = {'@id': 'c', 'images': [{'resource': {
        '@id': 'https://s/abc.jpg',
        'service': {'@id': 'https://s/iiif/abc'}}}]}
    ref = ic.canvas_image(can)
    assert ref.service_id == 'https://s/iiif/abc'


def test_canvas_image_p3_skips_auth_service_before_image_service():
    can = {'id': 'c', 'type': 'Canvas', 'items': [{'type': 'AnnotationPage', 'items': [
        {'type': 'Annotation', 'body': {
            'id': 'https://h/x/full/max/0/default.jpg', 'type': 'Image',
            'service': [
                {'id': 'https://s/auth', 'type': 'AuthProbeService2'},
                {'id': 'https://s/iiif/x', 'type': 'ImageService3',
                 'profile': 'level2'}]}}]}]}
    ref = ic.canvas_image(can)
    assert ref.service_id == 'https://s/iiif/x'


def test_image_url_and_full_size():
    assert ic.image_url('https://s/i', 'full', ic.full_size(3)) == 'https://s/i/full/max/0/default.jpg'
    assert ic.full_size(2) == 'full'


def _p3_canvas(body):
    return {'id': 'c', 'type': 'Canvas', 'items': [{
        'type': 'AnnotationPage', 'items': [
            {'type': 'Annotation', 'motivation': 'painting', 'body': body}]}]}


def test_canvas_image_static_body_without_service_has_no_service_id():
    ref = ic.canvas_image(_p3_canvas(
        {'id': 'https://example.org/images/p1.jpg', 'type': 'Image'}))
    assert ref.service_id is None
    assert ref.resource_id == 'https://example.org/images/p1.jpg'
    assert ref.version == 3


def test_canvas_image_iiif_shaped_body_without_service_splits_path():
    for url, base in [
            ('https://h/iiif/x/full/full/0/default.jpg', 'https://h/iiif/x'),
            ('https://h/iiif/x/full/max/0/default.jpg', 'https://h/iiif/x'),
            ('https://h/p/x/0,0,10,10/!200,200/90.5/gray.png', 'https://h/p/x'),
            ('https://h/p/x/full/pct:50/!0/color.webp', 'https://h/p/x')]:
        assert ic.canvas_image(_p3_canvas(
            {'id': url, 'type': 'Image'})).service_id == base, url


def test_canvas_image_p3_specific_resource_body():
    body = {'type': 'SpecificResource', 'source': {
        'id': 'https://h/x/full/max/0/default.jpg', 'type': 'Image',
        'service': [{'id': 'https://s/iiif/x', 'type': 'ImageService3',
                     'profile': 'level1'}]}}
    ref = ic.canvas_image(_p3_canvas(body))
    assert ref == ic.ImageRef('https://s/iiif/x', 3,
                              'https://h/x/full/max/0/default.jpg')


def test_canvas_image_p3_choice_of_specific_resources():
    body = {'type': 'Choice', 'items': [
        {'type': 'SpecificResource',
         'source': {'id': 'https://h/y/full/max/0/default.jpg',
                    'type': 'Image'}}]}
    assert ic.canvas_image(_p3_canvas(body)).service_id == 'https://h/y'

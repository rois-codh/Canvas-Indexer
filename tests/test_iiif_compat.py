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


def test_image_url_and_full_size():
    assert ic.image_url('https://s/i', 'full', ic.full_size(3)) == 'https://s/i/full/max/0/default.jpg'
    assert ic.full_size(2) == 'full'

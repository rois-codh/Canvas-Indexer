import copy
import urllib.parse

import responses

from conftest import load

CUR = 'https://example.org/jk/api/cur-p2'
MAN = 'https://example.org/iiif/p2/manifest.json'
C1 = 'https://example.org/iiif/p2/canvas/1'


def test_curation_search_top_level_metadata(ci):
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='curation', **{'from': 'curation'}, where='花')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['curationUrl'] == CUR
    assert r['curationLabel'] == 'Curation referencing P2'
    assert r['totalImages'] == 2
    assert r['curationThumbnail'].startswith('https://example.org/iiif/image2/img1/')


def test_canvas_search_level2_thumbnail(ci):
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='canvas', **{'from': 'canvas'}, where='face')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['manifestUrl'] == MAN
    assert r['manifestLabel'] == 'Test Manifest P2'
    assert r['canvasId'] == C1
    assert r['canvasLabel'] == 'p. 1'
    assert r['canvasIndex'] == 1
    assert r['fragment'] == 'xywh=100,200,300,400'
    assert r['canvas'] == 'https://example.org/iiif/image2/img1/info.json'
    assert r['canvasThumbnail'] == ('https://example.org/iiif/image2/img1/'
                                    '100,200,300,400/!200,200/0/default.jpg')
    assert r['curations'][0]['curationUrl'] == CUR


def test_canvas_search_level1_thumbnail(ci):
    ci.crawl([[('Create', CUR)]])
    r = ci.api(select='canvas', **{'from': 'canvas'}, where='hand')['results'][0]
    assert r['canvasIndex'] == 2
    assert r['canvasThumbnail'] == ('https://example.org/iiif/image2/img2/'
                                    '0,0,500,500/200,/0/default.jpg')


def test_parents(ci):
    ci.crawl([[('Create', CUR)]])
    resp = ci.client.get('/parents', query_string={
        'canvas': C1, 'xywh': '100,200,300,400'})
    assert resp.status_code == 200
    assert CUR in resp.get_data(as_text=True)


def test_facets(ci):
    ci.crawl([[('Create', CUR)]])
    facets = ci.client.get('/facets').get_json(force=True)['facets']
    tag = [f for f in facets if f['label'] == 'tag'][0]
    assert {v['label'] for v in tag['value']} == {'face', 'hand'}


def test_output_curation(ci):
    ci.crawl([[('Create', CUR)]])
    cur = ci.api(select='canvas', **{'from': 'canvas'}, where='face',
                 output='curation')
    assert cur['@type'] == 'cr:Curation'
    sel = cur['selections'][0]
    assert sel['within']['@id'] == MAN
    assert sel['within']['label'] == 'Test Manifest P2'
    assert sel['members'][0]['@id'] == C1 + '#xywh=100,200,300,400'
    assert sel['members'][0]['label'] == 'p. 1'


def test_delete_on_later_page_wins(ci):
    ci.crawl([[('Create', CUR)], [('Delete', CUR)]])
    assert ci.api(select='canvas', **{'from': 'canvas'}, where='face')['total'] == 0


def test_debug_index_keyword_filter(ci):
    ci.crawl([[('Create', CUR)]])
    ci.app.debug = True
    resp = ci.client.post('/', data={'q': 'face'})
    assert resp.status_code == 200
    assert b'image2/img1/100,200,300,400' in resp.data


def test_canvas_search_from_curation_metadata(ci):
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='canvas', **{'from': 'curation'}, where='花')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['canvasId'] == C1


def test_curation_thumbnail_uses_first_range(ci):
    doc = copy.deepcopy(load('curations/cur_p2.json'))
    doc['selections'].append({
        '@id': 'https://example.org/jk/api/cur-p2/range2',
        '@type': 'sc:Range', 'label': 'Second range',
        'members': [{
            '@id': 'https://example.org/iiif/p3/canvas/1#xywh=1,2,3,4',
            '@type': 'sc:Canvas', 'label': 'wing crop',
            'metadata': [{'label': 'tag', 'value': 'wing'}]}],
        'within': {'@id': 'https://example.org/iiif/p3/manifest.json',
                  '@type': 'sc:Manifest'}})
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='curation', **{'from': 'curation'}, where='花')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['curationThumbnail'].startswith(
        'https://example.org/iiif/image2/img1/')


def test_all_top_level_terms_get_thumbnail(ci):
    doc = copy.deepcopy(load('curations/cur_p2.json'))
    doc['metadata'] = [{'label': 'テーマ', 'value': '花'},
                       {'label': '作者', 'value': '北斎'}]
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    for where in ('花', '北斎'):
        res = ci.api(select='curation', **{'from': 'curation'}, where=where)
        assert res['total'] == 1
        r = res['results'][0]
        assert r['curationThumbnail'].startswith(
            'https://example.org/iiif/image2/img1/')

import urllib.parse

import pytest

CUR = 'https://example.org/jk/api/cur-p2'
MAN = 'https://example.org/iiif/p2/manifest.json'
C1 = 'https://example.org/iiif/p2/canvas/1'

# canvasindexer/api/views.py:235 does `docs.join(assocs).join(terms).all()`
# where `assocs` and `terms` are themselves Query objects (not mapped
# classes/relationships). This exact line has been fragile to SQLAlchemy
# version bumps since 2018 (commit 51af521 pinned SQLAlchemy==1.2.10 after
# 1.2.12 broke it with `AttributeError: 'BaseQuery' object has no attribute
# 'is_clause_element'`). Under the current pin (SQLAlchemy 2.0.43) it fails
# again, now with:
#   sqlalchemy.exc.InvalidRequestError: Don't know how to join to
#   <sqlalchemy.sql.selectable.Select object at 0x...>. Please use the
#   .select_from() method to establish an explicit left side, as well as
#   providing an explicit ON clause if not present already to help resolve
#   the ambiguity.
# This makes every /api request that reaches that line 500, regardless of
# `select`/`where`/results. Confirmed by full traceback; not a test-setup
# issue. To be fixed in Task 1.2 (removes these xfails).
API_JOIN_XFAIL = pytest.mark.xfail(
    strict=True,
    reason=("baseline: canvasindexer/api/views.py:235 `docs.join(assocs)."
            "join(terms).all()` raises sqlalchemy.exc.InvalidRequestError "
            "(\"Don't know how to join to <Select ...>. Please use the "
            ".select_from() method...\") under SQLAlchemy 2.0.43 for every "
            "/api request; pre-existing fragility (see commit 51af521, "
            "which pinned SQLAlchemy 1.2.10 after this same line broke "
            "under 1.2.12 in 2018)."))


@API_JOIN_XFAIL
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


@API_JOIN_XFAIL
def test_canvas_search_level1_thumbnail(ci):
    ci.crawl([[('Create', CUR)]])
    r = ci.api(select='canvas', **{'from': 'canvas'}, where='hand')['results'][0]
    assert r['canvasIndex'] == 2
    assert r['canvasThumbnail'] == ('https://example.org/iiif/image2/img2/'
                                    '0,0,500,500/200,/0/default.jpg')


@API_JOIN_XFAIL
def test_curation_search_top_level_metadata(ci):
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='curation', **{'from': 'curation'}, where='花')
    assert res['total'] == 1
    r = res['results'][0]
    assert r['curationUrl'] == CUR
    assert r['curationLabel'] == 'Curation referencing P2'
    assert r['totalImages'] == 2
    assert r['curationThumbnail'].startswith('https://example.org/iiif/image2/img1/')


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


@API_JOIN_XFAIL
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


@API_JOIN_XFAIL
def test_delete_on_later_page_wins(ci):
    ci.crawl([[('Create', CUR)], [('Delete', CUR)]])
    assert ci.api(select='canvas', **{'from': 'canvas'}, where='face')['total'] == 0


@pytest.mark.xfail(
    strict=True,
    reason=("baseline: string-based Query.join removed in SQLAlchemy 2.0 "
            "(canvasindexer/api/views.py:73 `Canvas.query.join('terms', "
            "'term')` raises sqlalchemy.exc.ArgumentError: \"Join target, "
            "typically a FROM expression, or ORM relationship attribute "
            "expected, got 'terms'.\")"))
def test_debug_index_keyword_filter(ci):
    ci.crawl([[('Create', CUR)]])
    ci.app.debug = True
    resp = ci.client.post('/', data={'q': 'face'})
    assert resp.status_code == 200
    assert b'image2/img1/100,200,300,400' in resp.data

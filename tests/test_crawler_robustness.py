""" Regression tests for crawler robustness against malformed/unreachable
    remote resources: manifests that return HTTP 200 with a non-dict JSON
    body (e.g. `null`, seen in production for
    https://www.dheq.org/repo/iiif/2/6198/manifest), curations that can't be
    fetched at all, unreachable Activity Stream pages, and crawl() raising
    during application startup.
"""

import responses

from conftest import PG_URI, _write_cfg, reset_db

CUR2 = 'https://example.org/jk/api/cur-p2'
CUR3 = 'https://example.org/jk/api/cur-p3'
MAN2 = 'https://example.org/iiif/p2/manifest.json'
MAN3 = 'https://example.org/iiif/p3/manifest.json'
AS_URL = 'https://example.org/jk/as/collection.json'


def _canvas(ci, where):
    return ci.api(select='canvas', **{'from': 'canvas'}, where=where)


# --- (a) get_referenced: non-200/exception-only failure detection missed a
#         200 response whose body is not a JSON object -------------------

def test_manifest_returns_json_null(ci):
    ci.rsps.upsert(responses.GET, MAN2, json=None)
    ci.crawl([[('Create', CUR2)]])
    assert _canvas(ci, 'face')['total'] == 0


def test_manifest_returns_json_list(ci):
    ci.rsps.upsert(responses.GET, MAN2, json=[1, 2, 3])
    ci.crawl([[('Create', CUR2)]])
    assert _canvas(ci, 'face')['total'] == 0


def test_manifest_returns_non_json_body(ci):
    ci.rsps.upsert(responses.GET, MAN2, body='not json at all',
                    content_type='text/plain')
    ci.crawl([[('Create', CUR2)]])
    assert _canvas(ci, 'face')['total'] == 0


def test_broken_manifest_does_not_block_other_curations_in_same_crawl(ci):
    # one curation (cur-p2) points at a manifest that returns `null`; a
    # second curation (cur-p3) in the same crawl, with a good manifest, must
    # still be indexed.
    ci.rsps.upsert(responses.GET, MAN2, json=None)
    ci.crawl([[('Create', CUR2), ('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 1
    assert res['results'][0]['manifestUrl'] == MAN3


# --- (b) process_curation_create: curation itself can't be fetched -------

def test_curation_404_is_skipped_other_curations_still_indexed(ci):
    ci.rsps.replace(responses.GET, CUR2, status=404)
    ci.crawl([[('Create', CUR2), ('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 1
    assert res['results'][0]['manifestUrl'] == MAN3


def test_curation_returns_json_null_is_skipped(ci):
    ci.rsps.replace(responses.GET, CUR2, json=None)
    ci.crawl([[('Create', CUR2), ('Create', CUR3)]])
    res = _canvas(ci, 'face')
    assert res['total'] == 1
    assert res['results'][0]['manifestUrl'] == MAN3


# --- AS page dereference failures must not crash the crawl ---------------

def test_unreachable_last_as_page_stops_crawl_cleanly(ci):
    ci.rsps.upsert(responses.GET, AS_URL, json={
        'type': 'OrderedCollection', 'id': AS_URL,
        'first': {'id': 'https://example.org/jk/as/page1'},
        'last': {'id': 'https://example.org/jk/as/page1'}})
    # 'page1' (the 'last' page) is never registered -> 404 via responses
    from canvasindexer.crawler.crawler import crawl
    crawl()  # must not raise


def test_unreachable_prev_as_page_stops_crawl_cleanly(ci):
    # two pages; 'prev' of the last page points at a page that 404s
    coll = {
        'type': 'OrderedCollection', 'id': AS_URL,
        'first': {'id': 'https://example.org/jk/as/page1'},
        'last': {'id': 'https://example.org/jk/as/page2'}}
    page2 = {
        'type': 'OrderedCollectionPage', 'id': 'https://example.org/jk/as/page2',
        'partOf': AS_URL, 'orderedItems': [],
        'prev': {'id': 'https://example.org/jk/as/page1'}}
    ci.rsps.upsert(responses.GET, AS_URL, json=coll)
    ci.rsps.upsert(responses.GET, page2['id'], json=page2)
    # page1 (the 'prev' page) is never registered -> 404 via responses
    from canvasindexer.crawler.crawler import crawl
    crawl()  # must not raise


# --- (c) create_app: startup crawl() raising must not kill the app -------

def test_startup_crawl_error_does_not_prevent_app_from_serving(
        tmp_path, mock_iiif, monkeypatch):
    if PG_URI:
        reset_db(PG_URI)
        db_uri = PG_URI
    else:
        db_uri = 'sqlite:///{}'.format(tmp_path / 'index.db')
    _write_cfg(db_uri, tmp_path / 'log.txt', interval=3600)

    def _boom():
        raise RuntimeError('simulated startup crawl failure')

    monkeypatch.setattr('canvasindexer.crawl', _boom)

    from canvasindexer import create_app
    app = create_app()
    try:
        client = app.test_client()
        resp = client.get('/facets')
        assert resp.status_code == 200
    finally:
        sched = getattr(app, 'scheduler', None)
        if sched is not None and sched.running:
            sched.shutdown(wait=False)
        with app.app_context():
            from canvasindexer.models import db
            db.session.remove()
            db.engine.dispose()

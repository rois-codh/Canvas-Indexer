""" Failures must neither lose curations nor block or duplicate others. """

import json
import http.server
import datetime
import socket
import threading

import pytest
import responses

from conftest import (AS_URL, PG_URI, _write_cfg, load, make_as_pages,
                      reset_db)

CUR2 = 'https://example.org/jk/api/cur-p2'
CUR3 = 'https://example.org/jk/api/cur-p3'
MAN2 = 'https://example.org/iiif/p2/manifest.json'
INFO2 = 'https://example.org/iiif/image2/img{}/info.json'
OLD = '2026-01-01T00:00:00'


def now():
    return datetime.datetime.utcnow().isoformat()


def publish(ci, *acts):
    """ acts: (type, curation id, endTime), oldest first """
    coll, pages = make_as_pages([[a[:2]] for a in acts])
    for page, act in zip(pages, acts):
        page['orderedItems'][0]['endTime'] = act[2]
        ci.rsps.upsert(responses.GET, page['id'], json=page)
    ci.rsps.upsert(responses.GET, AS_URL, json=coll)


def crawl():
    from canvasindexer.crawler.crawler import crawl as c
    c()


def total(ci, where='face', select='canvas'):
    return ci.api(select=select, where=where)['total']


def pending(ci):
    from canvasindexer.models import PendingCuration
    with ci.app.app_context():
        return [(p.curation_uri, p.attempts)
                for p in PendingCuration.query.all()]


def test_failed_update_keeps_old_entries_and_is_retried(ci):
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    assert total(ci) == 1
    new = load('curations/cur_p2.json')
    new['metadata'] = [{'label': 'L', 'value': 'updated'}]
    publish(ci, ('Create', CUR2, OLD), ('Update', CUR2, now()))
    ci.rsps.upsert(responses.GET, CUR2, status=503)
    crawl()
    assert total(ci) == 1
    assert pending(ci) == [(CUR2, 0)]
    ci.rsps.upsert(responses.GET, CUR2, json=new)
    crawl()
    assert total(ci, 'updated', 'curation') == 1
    assert pending(ci) == []


def test_processing_error_rolls_back_completely(ci, monkeypatch):
    import canvasindexer.crawler.crawler as cr
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    parents = '/parents?canvas=https://example.org/iiif/p2/canvas/1'
    before = ci.client.get(parents).get_json()
    assert before['parents'] == [CUR2]

    def boom(*args):
        raise RuntimeError('boom')
    publish(ci, ('Create', CUR2, OLD), ('Update', CUR2, now()))
    with monkeypatch.context() as m:
        m.setattr(cr, 'process_curation_create', boom)
        crawl()
    assert total(ci) == 1
    assert ci.client.get(parents).get_json() == before
    crawl()
    assert total(ci) == 1
    assert pending(ci) == []


def test_missing_manifest_is_retried(ci):
    ci.rsps.upsert(responses.GET, MAN2, json=None)
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    crawl()
    assert total(ci) == 0
    assert pending(ci) == [(CUR2, 1)]
    ci.rsps.upsert(responses.GET, MAN2, json=load('iiif/manifest_p2.json'))
    crawl()
    assert total(ci) == 1
    assert pending(ci) == []
    facets = ci.client.get('/facets').get_json()['facets']
    assert 'face' in [v['value'] and v['label']
                      for f in facets for v in f['value']]


def test_gives_up_eventually(ci, monkeypatch):
    monkeypatch.setattr('canvasindexer.crawler.crawler.MAX_ATTEMPTS', 2)
    ci.rsps.upsert(responses.GET, CUR2, status=404)
    publish(ci, ('Create', CUR2, OLD))
    for _ in range(3):
        crawl()
    assert pending(ci) == []


def test_delete_cancels_retry(ci):
    ci.rsps.upsert(responses.GET, CUR2, status=503)
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    assert len(pending(ci)) == 1
    publish(ci, ('Create', CUR2, OLD), ('Delete', CUR2, now()))
    crawl()
    assert pending(ci) == []


@pytest.mark.parametrize('case', ['info', 'label', 'metadata', 'within',
                                  'selections', 'number'])
def test_malformed_curation_does_not_block_others(ci, case):
    doc = load('curations/cur_p2.json')
    if case == 'info':
        for i in (1, 2):
            ci.rsps.upsert(responses.GET, INFO2.format(i), json=None)
    elif case == 'number':
        doc['selections'] = 5
    elif case in ('metadata', 'selections'):
        doc[case] = None
    elif case == 'within':
        del doc['selections'][0]['within']
    else:
        del doc[case]
    ci.rsps.upsert(responses.GET, CUR2, json=doc)
    # crawled newest first, so the malformed one comes before cur-p3
    publish(ci, ('Create', CUR3, OLD), ('Create', CUR2, now()))
    crawl()
    assert ci.api(select='curation', where='face')['results'][-1][
        'curationUrl'] == CUR3
    if case in ('info', 'label', 'metadata'):
        assert total(ci) == 2


def test_delete_then_create_on_same_canvas(ci):
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    other = 'https://example.org/jk/api/other'
    doc = load('curations/cur_p2.json')
    doc['@id'] = other
    ci.rsps.upsert(responses.GET, other, json=doc)
    publish(ci, ('Create', CUR2, OLD), ('Create', other, now()),
            ('Delete', CUR2, now()))
    crawl()
    assert total(ci) == 1
    assert pending(ci) == []


def test_curation_posing_as_another_is_not_indexed(ci):
    doc = load('curations/cur_p2.json')
    doc['@id'] = CUR3
    ci.rsps.upsert(responses.GET, CUR2, json=doc)
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    assert total(ci) == 0


def test_published_during_crawl_is_picked_up_next_time(ci, monkeypatch):
    import canvasindexer.crawler.crawler as cr
    publish(ci, ('Create', CUR3, OLD))
    orig, seen = cr.index_activity, []

    def slow(*args, **kwargs):
        seen.append(now())
        return orig(*args, **kwargs)
    monkeypatch.setattr(cr, 'index_activity', slow)
    crawl()
    publish(ci, ('Create', CUR3, OLD), ('Create', CUR2, seen[0]))
    crawl()
    assert total(ci) == 2


def test_overlapping_crawls_do_not_duplicate(ci, monkeypatch):
    import canvasindexer.crawler.crawler as cr
    publish(ci, ('Create', CUR2, OLD))
    inside, go = threading.Event(), threading.Event()
    orig = cr.crawl_single

    def slow(*args):
        inside.set()
        assert go.wait(20)
        return orig(*args)
    monkeypatch.setattr(cr, 'crawl_single', slow)
    first = threading.Thread(target=crawl)
    first.start()
    assert inside.wait(20)
    crawl()  # returns immediately instead of waiting in slow()
    go.set()
    first.join(20)
    from canvasindexer.models import CrawlLog, Curation
    with ci.app.app_context():
        assert CrawlLog.query.count() == 1
        uris = [c.curation_uri for c in Curation.query.all()]
    assert uris and len(uris) == len(set(uris))


def test_existing_index_is_served_during_first_crawl(tmp_path, mock_iiif,
                                                     monkeypatch):
    if PG_URI:
        reset_db(PG_URI)
    uri = PG_URI or 'sqlite:///{}'.format(tmp_path / 'index.db')
    _write_cfg(uri, tmp_path / 'log.txt', interval=3600)
    from canvasindexer import create_app
    from canvasindexer.models import CrawlLog, db
    started, go = threading.Event(), threading.Event()

    def slow_crawl():
        started.set()
        go.wait(20)

    _write_cfg(uri, tmp_path / 'log.txt', interval=-1)
    first = create_app()
    with first.app_context():
        db.session.add(CrawlLog(new_canvases=0, datetime=OLD))
        db.session.commit()
        db.engine.dispose()
    _write_cfg(uri, tmp_path / 'log.txt', interval=3600)
    monkeypatch.setattr('canvasindexer.crawl', slow_crawl)
    app = create_app()  # would block for 20 s
    try:
        assert started.wait(5)
        assert not go.is_set()
        assert app.test_client().get('/facets').status_code == 200
    finally:
        go.set()
        app.scheduler.shutdown()
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


# --- access ----------------------------------------------------------------

def test_crawl_url_is_off_by_default(ci):
    assert ci.client.get('/crawl').status_code == 404
    ci.app.cfg.cfg['allow_http_trigger'] = True
    publish(ci, ('Create', CUR2, OLD))
    assert ci.client.get('/crawl').status_code == 200


@pytest.mark.parametrize('job_id', [-1, None, True, '1', 99])
def test_callback_needs_an_open_job(ci, job_id):
    from canvasindexer.models import BotState, db
    publish(ci, ('Create', CUR2, OLD))
    crawl()
    with ci.app.app_context():
        db.session.add(BotState(bot_url='b', waiting_job_id=-1,
                                finished_canvases='[]'))
        db.session.add(BotState(bot_url='c', waiting_job_id=1,
                                finished_canvases='[]'))
        db.session.commit()
    uri = 'https://example.org/iiif/p2/canvas/1#xywh=100,200,300,400'
    body = {'results': [{'canvas_uri': uri, 'tags': ['INJECTED']}]}
    resp = ci.client.post('/callback', json=dict(body, job_id=job_id))
    assert resp.status_code == 400
    assert total(ci, 'INJECTED') == 0
    assert ci.client.post('/callback',
                          json=dict(body, job_id=1)).status_code == 200
    assert total(ci, 'INJECTED') == 1


# --- fetching --------------------------------------------------------------

@pytest.fixture
def server():
    """ Accepts connections, records what it receives, never answers. """
    srv = socket.create_server(('127.0.0.1', 0))
    received = []

    def run():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            conn.settimeout(1)
            try:
                received.append(conn.recv(100))
            except OSError:
                received.append(b'')
            received.append(conn)
    threading.Thread(target=run, daemon=True).start()
    yield 'http://127.0.0.1:{}/'.format(srv.getsockname()[1]), received
    srv.close()


def test_non_public_address_is_refused(server):
    from canvasindexer.crawler import fetch
    url, received = server
    fetch.reset_host_failures()
    with pytest.raises(fetch.BlockedAddress):
        fetch.get_json(url)
    assert b'GET' not in b''.join(r for r in received
                                  if isinstance(r, bytes))


@pytest.fixture
def intranet():
    """ A server on a private address with an Activity Stream, one curation
        and its Manifest. """
    docs = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(docs.get(self.path)).encode()
            self.send_response(200 if self.path in docs else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}'.format(srv.server_port), docs
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize('sources,allow,refused', [
    (['{}/as'], False, False),                     # same server as the stream
    (['http://127.0.0.1:1/as'], False, True),      # other port
    (['https://example.org/as'], False, True),
    (['https://example.org/as'], True, False),
])
def test_private_addresses(intranet, monkeypatch, sources, allow, refused):
    from canvasindexer.crawler import crawler, fetch
    base, docs = intranet
    docs['/doc'] = {'label': 'x'}
    fetch.reset_host_failures()
    monkeypatch.setitem(crawler.cfg.cfg, 'as_sources',
                        [s.format(base) for s in sources])
    monkeypatch.setitem(crawler.cfg.cfg, 'allow_private_addresses', allow)
    got = crawler.get_referenced({'object': base + '/doc'}, 'object')
    assert got == ('{}' if refused else {'label': 'x'})


def test_allow_private_addresses_is_read_from_config(tmp_path):
    from canvasindexer.config import Cfg
    path = tmp_path / 'c.ini'
    path.write_text('[crawler]\ninterval = 5\n')
    assert Cfg(str(path)).allow_private_addresses() is False
    path.write_text('[crawler]\nallow_private_addresses = true\n')
    assert Cfg(str(path)).allow_private_addresses() is True


def test_silent_server_times_out_and_is_skipped(server, monkeypatch):
    from canvasindexer.crawler import fetch
    url, _ = server
    fetch.reset_host_failures()
    monkeypatch.setattr(fetch, 'TIMEOUT', (0.2, 0.2))
    for _ in range(fetch.MAX_HOST_FAILURES):
        with pytest.raises(Exception, match='[Tt]imed out'):
            fetch.get_json(url, public_only=False)
    with pytest.raises(fetch.FetchError, match='unreachable earlier'):
        fetch.get_json(url, public_only=False)
    fetch.reset_host_failures()


def test_size_limit(mock_iiif, monkeypatch):
    from canvasindexer.crawler import fetch
    fetch.reset_host_failures()
    monkeypatch.setattr(fetch, 'MAX_BYTES', 10)
    with pytest.raises(fetch.FetchError, match='larger'):
        fetch.get_json(MAN2)

import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests' / 'fixtures'
sys.path.insert(0, str(ROOT))

# Module-level Cfg() instances in canvasindexer read this at import time,
# so it must be set before canvasindexer is imported.
_CFG_DIR = pathlib.Path(tempfile.mkdtemp(prefix='ci-test-'))
_CFG_PATH = _CFG_DIR / 'config.ini'
os.environ['CANVAS_INDEXER_CONFIG'] = str(_CFG_PATH)

AS_URL = 'https://example.org/jk/as/collection.json'


def _write_cfg(db_uri, log_path, interval=-1):
    _CFG_PATH.write_text(
        '[shared]\n'
        'db_uri = {}\n'
        '[crawler]\n'
        'as_sources = {}\n'
        'interval = {}\n'
        'log_file = {}\n'
        '[api]\n'
        'server_url = http://localhost:5005\n'
        'api_path = api\n'.format(db_uri, AS_URL, interval, log_path))
    _refresh_module_cfgs()


def _refresh_module_cfgs():
    """ canvasindexer.crawler.crawler and canvasindexer.crawler.enhancer each
        cache a module-level `cfg = Cfg()` at import time (read once, then
        reused on every log() call rather than re-parsing the config file on
        every one of the many log() calls a crawl makes -- that would be a
        needless cost on a production hot path). Tests, however, rewrite the
        config file per test (different db_uri/log_file). Rebind those
        modules' cached `cfg` here, right after writing a new config, so
        each test's crawl() and log() calls see it -- without paying a
        per-call Cfg() cost in production. Only touches modules already
        imported; the first import of each naturally picks up the
        just-written config on its own.
    """
    for modname in ('canvasindexer.crawler.crawler',
                    'canvasindexer.crawler.enhancer'):
        mod = sys.modules.get(modname)
        if mod is not None:
            mod.cfg = mod.Cfg()


_write_cfg('sqlite:///{}'.format(_CFG_DIR / 'init.db'), _CFG_DIR / 'log.txt')

import pytest    # noqa: E402
import responses  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import NullPool       # noqa: E402

PG_URI = os.environ.get('CI_TEST_DB_URI')


def _db_name(uri):
    from sqlalchemy.engine import make_url
    return make_url(uri).database or ''


def pytest_configure(config):
    # reset_db drops the public schema before every test. Refuse to touch
    # anything that does not look like a dedicated test database.
    if PG_URI and not _db_name(PG_URI).endswith('_test'):
        pytest.exit(
            'Refusing to run: CI_TEST_DB_URI database "{}" does not end with '
            '"_test". The test suite drops its public schema; point it at a '
            'dedicated test database (e.g. canvasindexer_test).'.format(
                _db_name(PG_URI)), returncode=4)


def reset_db(uri):
    eng = create_engine(uri, poolclass=NullPool)
    with eng.begin() as conn:
        conn.execute(text('DROP SCHEMA public CASCADE'))
        conn.execute(text('CREATE SCHEMA public'))
    eng.dispose()


def load(rel):
    return json.loads((FIX / rel).read_text())


def make_as_pages(pages):
    """ pages: list of pages, each a list of (activity_type, curation_id).
        Returns (collection_dict, [page_dict, ...]) linked via prev/next.
    """
    n = len(pages)
    ids = ['https://example.org/jk/as/page{}'.format(i + 1) for i in range(n)]
    coll = load('as/collection.json')
    coll['first']['id'] = ids[0]
    coll['last']['id'] = ids[-1]
    out = []
    for i, acts in enumerate(pages):
        page = {'type': 'OrderedCollectionPage', 'id': ids[i],
                'partOf': AS_URL, 'orderedItems': []}
        if i > 0:
            page['prev'] = {'type': 'OrderedCollectionPage', 'id': ids[i - 1]}
        if i < n - 1:
            page['next'] = {'type': 'OrderedCollectionPage', 'id': ids[i + 1]}
        for j, (atype, cur_id) in enumerate(acts):
            page['orderedItems'].append({
                '@context': 'https://www.w3.org/ns/activitystreams',
                'id': 'act-{}-{}'.format(i, j), 'type': atype,
                'endTime': '2026-01-0{}T00:00:0{}'.format(i + 1, j),
                'object': {'@id': cur_id, '@type': 'cr:Curation'}})
        out.append(page)
    return coll, out


CURATIONS = {
    'https://example.org/jk/api/cur-p2': 'curations/cur_p2.json',
    'https://example.org/jk/api/cur-p3': 'curations/cur_p3.json',
    'https://example.org/jk/api/cur-p3w': 'curations/cur_p3_within_id.json',
}
STATIC = {
    'https://example.org/iiif/p2/manifest.json': 'iiif/manifest_p2.json',
    'https://example.org/iiif/p3/manifest.json': 'iiif/manifest_p3.json',
    'https://example.org/iiif/image2/img1/info.json': 'iiif/info_image2_img1.json',
    'https://example.org/iiif/image2/img2/info.json': 'iiif/info_image2_img2.json',
    'https://example.org/iiif/image3/img1/info.json': 'iiif/info_image3_img1.json',
    'https://example.org/iiif/image3/img2/info.json': 'iiif/info_image3_img2.json',
}


@pytest.fixture
def mock_iiif():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        for url, rel in {**CURATIONS, **STATIC}.items():
            rsps.add(responses.GET, url, json=load(rel))
        yield rsps


class CI:
    def __init__(self, rsps):
        self.rsps = rsps
        from canvasindexer import create_app
        self.app = create_app()
        self.client = self.app.test_client()

    def crawl(self, pages):
        from canvasindexer.crawler.crawler import crawl
        coll, page_dicts = make_as_pages(pages)
        self.rsps.upsert(responses.GET, AS_URL, json=coll)
        for p in page_dicts:
            self.rsps.upsert(responses.GET, p['id'], json=p)
        crawl()

    def api(self, **params):
        resp = self.client.get('/api', query_string=params)
        assert resp.status_code == 200, resp.get_data(as_text=True)
        return resp.get_json(force=True)


@pytest.fixture
def ci(tmp_path, mock_iiif):
    if PG_URI:
        reset_db(PG_URI)
        db_uri = PG_URI
    else:
        db_uri = 'sqlite:///{}'.format(tmp_path / 'index.db')
    _write_cfg(db_uri, tmp_path / 'log.txt')
    inst = CI(mock_iiif)
    yield inst
    from canvasindexer.models import db
    with inst.app.app_context():
        db.session.remove()
        db.engine.dispose()

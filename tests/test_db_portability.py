import responses

from conftest import load

CUR = 'https://example.org/jk/api/cur-p2'


# ~1500 non-repeating CJK characters (~4.5 kB UTF-8). PostgreSQL does not
# compress this enough to fit a B-tree index row (max ~2.7 kB), so any
# unique constraint / index on Term.term or Curation.curation_uri would make
# the INSERT fail with ProgramLimitExceeded and abort the crawl.
LONG_CJK = ''.join(chr(0x4E00 + (i * 7919) % 20000) for i in range(1500))


def test_long_metadata_value(ci):
    # Term.term was String(255): SQLite ignores the length, PostgreSQL raised
    # StringDataRightTruncation and aborted the crawl.
    doc = load('curations/cur_p2.json')
    long_value = 'long description ' * 60  # 1020 chars
    doc['selections'][0]['members'][0]['metadata'].append(
        {'label': 'description', 'value': long_value})
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='canvas', **{'from': 'canvas'}, where='long description')
    assert res['total'] == 1
    assert res['results'][0]['canvasIndex'] == 1


def test_long_incompressible_metadata_values(ci):
    assert len(LONG_CJK.encode('utf-8')) > 4000
    doc = load('curations/cur_p2.json')
    doc['metadata'] = [{'label': 'summary', 'value': LONG_CJK}]
    doc['selections'][0]['members'][0]['metadata'].append(
        {'label': 'description', 'value': LONG_CJK[::-1]})
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='canvas', **{'from': 'canvas'},
                 where=LONG_CJK[::-1][:20])
    assert res['total'] == 1
    assert res['results'][0]['canvasIndex'] == 1
    curs = ci.api(select='curation', where_metadata_label='summary',
                  where_metadata_value=LONG_CJK)
    assert curs['total'] == 1
    assert curs['results'][0]['curationUrl'] == CUR


def test_long_label(ci):
    doc = load('curations/cur_p2.json')
    doc['selections'][0]['members'][0]['metadata'].append(
        {'label': 'L' * 400, 'value': 'x'})
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    assert ci.api(select='canvas', **{'from': 'canvas'},
                  where_metadata_label='L' * 400,
                  where_metadata_value='x')['total'] == 1


def test_results_in_stable_index_order_with_paging(ci):
    ci.crawl([[('Create', CUR)]])
    # fuzzy 'a' matches tags 'face' and 'hand'
    res = ci.api(select='canvas', **{'from': 'canvas'}, where='a')
    assert [r['canvasIndex'] for r in res['results']] == [1, 2]
    page2 = ci.api(select='canvas', **{'from': 'canvas'}, where='a',
                   start=1, limit=1)
    assert [r['canvasIndex'] for r in page2['results']] == [2]


def test_update_activity_reindexes(ci):
    ci.crawl([[('Create', CUR)], [('Update', CUR)]])
    res = ci.api(select='canvas', **{'from': 'canvas'}, where='face')
    assert res['total'] == 1

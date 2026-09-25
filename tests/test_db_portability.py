import responses

from conftest import load

CUR = 'https://example.org/jk/api/cur-p2'


def test_long_metadata_value(ci):
    # Term.term is String(255): SQLite ignores the length, PostgreSQL raises
    # StringDataRightTruncation and aborts the crawl.
    doc = load('curations/cur_p2.json')
    long_value = 'long description ' * 60  # 1020 chars
    doc['selections'][0]['members'][0]['metadata'].append(
        {'label': 'description', 'value': long_value})
    ci.rsps.upsert(responses.GET, CUR, json=doc)
    ci.crawl([[('Create', CUR)]])
    res = ci.api(select='canvas', **{'from': 'canvas'}, where='long description')
    assert res['total'] == 1
    assert res['results'][0]['canvasIndex'] == 1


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

""" Regression test: all outbound crawler HTTP requests (Activity Stream,
    curation, manifest, info.json) must carry an identifying User-Agent.
    Some IIIF servers reject the default python-requests User-Agent (e.g.
    HTTP 403 from
    https://iiif.nichibun.ac.jp/IIIF/manifest/YSD/002418481.json).
"""

from conftest import AS_URL

CUR2 = 'https://example.org/jk/api/cur-p2'
MAN2 = 'https://example.org/iiif/p2/manifest.json'
INFO2_1 = 'https://example.org/iiif/image2/img1/info.json'
INFO2_2 = 'https://example.org/iiif/image2/img2/info.json'


def test_crawl_sends_identifying_user_agent_on_all_requests(ci):
    from canvasindexer import __version__
    from canvasindexer.crawler.crawler import USER_AGENT

    expected = ('Canvas-Indexer/{} '
               '(+https://github.com/rois-codh/Canvas-Indexer)'
               ).format(__version__)
    assert USER_AGENT == expected

    ci.crawl([[('Create', CUR2)]])

    requested_urls = {c.request.url.split('?')[0] for c in ci.rsps.calls}
    # sanity check: the URLs we care about were actually requested
    assert AS_URL in requested_urls
    assert CUR2 in requested_urls
    assert MAN2 in requested_urls
    assert INFO2_1 in requested_urls
    assert INFO2_2 in requested_urls

    checked = 0
    for call in ci.rsps.calls:
        url = call.request.url.split('?')[0]
        if url in (AS_URL, CUR2, MAN2, INFO2_1, INFO2_2) or \
                'jk/as/page' in url:
            assert call.request.headers['User-Agent'] == expected, url
            checked += 1
    assert checked >= 5

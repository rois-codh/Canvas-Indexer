""" Regression tests for crawler log messages:

    - get_referenced must log the actual failure reason (HTTP status for a
      non-200 response, or the exception class + message for any other
      failure) together with the URL, instead of just "Error Exception."
      with no status.
    - index_canvases_in_cur_selection's canvas-skip log must use ic.get_id()
      so P3-style range members (identified by `id` rather than `@id`) are
      logged with their real identifier instead of "None".
"""

import requests
import responses

CUR2 = 'https://example.org/jk/api/cur-p2'
CUR3 = 'https://example.org/jk/api/cur-p3'
MAN2 = 'https://example.org/iiif/p2/manifest.json'
MAN3 = 'https://example.org/iiif/p3/manifest.json'


def _log_text(tmp_path):
    return (tmp_path / 'log.txt').read_text()


def test_manifest_404_is_logged_with_status_and_url(ci, tmp_path):
    ci.rsps.replace(responses.GET, MAN2, status=404)
    ci.crawl([[('Create', CUR2)]])
    text = _log_text(tmp_path)
    assert '404' in text
    assert MAN2 in text


def test_manifest_connection_error_is_logged_with_class_message_and_url(
        ci, tmp_path):
    ci.rsps.replace(responses.GET, MAN2,
                    body=requests.exceptions.ConnectionError('boom'))
    ci.crawl([[('Create', CUR2)]])
    text = _log_text(tmp_path)
    assert 'ConnectionError' in text
    assert 'boom' in text
    assert MAN2 in text


def test_p3_style_member_not_in_manifest_is_logged_with_its_id(ci, tmp_path):
    missing_id = 'https://example.org/iiif/p3/canvas/999'
    from conftest import load
    cur_dict = load('curations/cur_p3.json')
    cur_dict['selections'][0]['members'].append({
        'id': missing_id, 'type': 'Canvas', 'label': 'not in manifest'})
    ci.rsps.replace(responses.GET, CUR3, json=cur_dict)
    ci.crawl([[('Create', CUR3)]])
    text = _log_text(tmp_path)
    assert missing_id in text

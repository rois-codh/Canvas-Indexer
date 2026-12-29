""" Outbound HTTP for the crawler.

    Curations are user content, so the Manifest and image service URLs in them
    are untrusted: every request has timeouts, a size limit and an overall
    deadline, and connections to non-public addresses are refused.
"""

import ipaddress
import json
import time
from urllib.parse import urlsplit
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.util.retry import Retry
from canvasindexer import __version__

# Some IIIF servers reject the default python-requests User-Agent (e.g. HTTP
# 403 from https://iiif.nichibun.ac.jp/IIIF/manifest/YSD/002418481.json).
# Identify ourselves so such servers can allowlist us instead.
USER_AGENT = ('Canvas-Indexer/{} '
             '(+https://github.com/rois-codh/Canvas-Indexer)'
             ).format(__version__)

TIMEOUT = (10, 30)       # seconds to connect / between received bytes
MAX_SECONDS = 180        # for a whole response body
MAX_BYTES = 100 * 1024 * 1024
MAX_HOST_FAILURES = 2    # unreachable that often -> skip host in this crawl

_host_failures = {}


class FetchError(Exception):
    pass


class BlockedAddress(Exception):
    """ The host is not publicly routable. (Not an OSError, so no retries.) """


def reset_host_failures():
    _host_failures.clear()


def _check_peer(sock):
    # Checked on the connected socket, before anything is sent, so neither
    # redirects nor DNS answers that change between lookups get around it.
    addr = ipaddress.ip_address(sock.getpeername()[0].split('%')[0])
    addr = getattr(addr, 'ipv4_mapped', None) or addr
    if not addr.is_global or addr.is_multicast:
        sock.close()
        raise BlockedAddress(
            'refusing to connect to non-public address {}'.format(addr))
    return sock


class _PublicHTTPConnection(HTTPConnection):
    def _new_conn(self):
        return _check_peer(super()._new_conn())


class _PublicHTTPSConnection(HTTPSConnection):
    def _new_conn(self):
        return _check_peer(super()._new_conn())


class _PublicHTTPPool(HTTPConnectionPool):
    ConnectionCls = _PublicHTTPConnection


class _PublicHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _PublicHTTPSConnection


class PublicOnlyAdapter(HTTPAdapter):
    """ Does not apply to requests sent through a configured HTTP proxy. """

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            'http': _PublicHTTPPool, 'https': _PublicHTTPSPool}


def requests_retry_session(retries=3, backoff_factor=0.2,
                           status_forcelist=(500, 502, 503, 504),
                           public_only=True):
    session = requests.Session()
    session.headers.update({'User-Agent': USER_AGENT})
    session.max_redirects = 5
    retry = Retry(total=retries, read=retries, connect=retries,
                  backoff_factor=backoff_factor,
                  status_forcelist=status_forcelist,
                  raise_on_status=False)
    # a server can't make us wait longer than our own timeouts
    retry.respect_retry_after_header = False
    adapter = (PublicOnlyAdapter if public_only else HTTPAdapter)(
        max_retries=retry)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def get_json(url, public_only=True):
    """ Return the parsed JSON document at url. Raises FetchError (unusable
        response) or a requests exception (connection problem).

        public_only=False is for URLs from the config file (Activity
        Streams), which may well be on localhost.
    """

    host = urlsplit(url).netloc if isinstance(url, str) else None
    if _host_failures.get(host, 0) >= MAX_HOST_FAILURES:
        raise FetchError('host {} was unreachable earlier in this crawl'
                         .format(host))
    deadline = time.monotonic() + MAX_SECONDS
    try:
        with requests_retry_session(public_only=public_only) as session, \
                session.get(url, timeout=TIMEOUT, stream=True) as resp:
            if resp.status_code != 200:
                raise FetchError('HTTP {}'.format(resp.status_code))
            body = bytearray()
            for chunk in resp.iter_content(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise FetchError('response larger than {} bytes'.format(
                        MAX_BYTES))
                if time.monotonic() > deadline:
                    raise FetchError('response took longer than {} s'.format(
                        MAX_SECONDS))
            encoding = resp.encoding
    except (requests.exceptions.ConnectionError,
            requests.exceptions.Timeout):
        _host_failures[host] = _host_failures.get(host, 0) + 1
        raise
    try:
        try:
            return json.loads(bytes(body))
        except UnicodeDecodeError:
            return json.loads(bytes(body).decode(encoding or 'latin-1'))
    except (ValueError, LookupError, RecursionError) as e:
        raise FetchError('not valid JSON ({})'.format(e.__class__.__name__))

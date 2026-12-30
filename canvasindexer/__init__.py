""" Canvas Indexer

    A flask web application that crawls Activity Streams for IIIF Canvases and
    offers a search API.
"""

# Set before any intra-package imports below: canvasindexer.crawler.crawler
# (imported a few lines down, transitively importing
# canvasindexer.crawler.enhancer) reads canvasindexer.__version__ at import
# time to build its User-Agent string, while this module is still mid-import.
__version__ = '2.0.0'

import atexit
import datetime
from flask import Flask
from flask_cors import CORS
from canvasindexer.config import Cfg
from canvasindexer.crawler.crawler import crawl
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger


def create_app(**kwargs):
    app = Flask(__name__)
    with app.app_context():
        CORS(app)
        app.cfg = Cfg()

        app.config['SQLALCHEMY_DATABASE_URI'] = app.cfg.db_uri()
        app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True}

        from canvasindexer.models import db, CrawlLog, create_tables
        db.init_app(app)
        create_tables(app.cfg.db_uri())

        from canvasindexer.api.views import pd
        app.register_blueprint(pd)

        if app.cfg.crawler_interval() > 0:
            job_args = {}
            if db.session.query(CrawlLog).first():
                # There is an index to serve already. Going through a large
                # Activity Stream takes minutes, so don't make requests wait.
                job_args['next_run_time'] = datetime.datetime.now()
            else:
                try:
                    crawl()
                except Exception:
                    app.logger.exception(
                        'Startup crawl failed; continuing to serve requests '
                        'without a fully populated index. The scheduled '
                        'crawl will retry.')
            scheduler = BackgroundScheduler()
            scheduler.start()
            scheduler.add_job(
                func=crawl,
                trigger=IntervalTrigger(seconds=app.cfg.crawler_interval()),
                id='crawl_job',
                name='crawl AS with interval set in config',
                replace_existing=True,
                **job_args)
            atexit.register(
                lambda: scheduler.running and scheduler.shutdown())
            # exposed so tests (and any other caller that owns this app) can
            # shut the scheduler down deterministically instead of relying on
            # atexit, which only fires at process exit
            app.scheduler = scheduler

        return app

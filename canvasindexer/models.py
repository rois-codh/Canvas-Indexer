from flask_sqlalchemy import SQLAlchemy
from canvasindexer.locks import index_lock

db = SQLAlchemy()


def create_tables(db_uri):
    """ Create missing tables; one process at a time, because workers starting
        together would otherwise race to create the same table.
    """

    with index_lock('setup', db_uri, blocking=True):
        db.create_all()


class TermCurationAssoc(db.Model):
    __tablename__ = 'term_curation_assoc'
    term_id = db.Column('term_id', db.Integer, db.ForeignKey('term.id'),
                        primary_key=True)
    curation_id = db.Column('curation_id', db.Integer,
                            db.ForeignKey('curation.id'), primary_key=True)
    # FIXME: allow for multiple assocs for a term curation pair if metadata
    #        type or actor is different (i.e. extend primary key)
    #        (currently no prob b/c only canvas metadata and language split
    #        between actors types)
    #        when changed has to be reflected in lo['term_cur_assoc_list']
    metadata_type = db.Column('metadata_type', db.String(255))
    actor = db.Column('actor', db.String(255))
    term = db.relationship('Term')
    curation = db.relationship('Curation')


class TermCanvasAssoc(db.Model):
    __tablename__ = 'term_canvas_assoc'
    term_id = db.Column('term_id', db.Integer, db.ForeignKey('term.id'),
                        primary_key=True)
    canvas_id = db.Column('canvas_id', db.Integer, db.ForeignKey('canvas.id'),
                          primary_key=True)
    # FIXME: allow for multiple assocs for a term canvas pair if metadata
    #        type or actor is different (i.e. extend primary key)
    #        (currently no prob b/c only canvas metadata and language split
    #        between actors types)
    #        when changed has to be reflected in lo['term_can_assoc_list']
    metadata_type = db.Column('metadata_type', db.String(255))
    actor = db.Column('actor', db.String(255))
    term = db.relationship('Term')
    canvas = db.relationship('Canvas')


class Term(db.Model):
    __tablename__ = 'term'
    id = db.Column(db.Integer, primary_key=True)
    term = db.Column(db.UnicodeText())
    qualifier = db.Column(db.UnicodeText())
    # No DB-level unique constraint on (term, qualifier): PostgreSQL B-tree
    # index rows are limited to ~2.7 kB, so long metadata values could not
    # be stored. The crawler dedupes terms via its lookup dicts instead.
    canvases = db.relationship('TermCanvasAssoc')
    curations = db.relationship('TermCurationAssoc')


class Canvas(db.Model):
    __tablename__ = 'canvas'
    id = db.Column(db.Integer, primary_key=True)
    canvas_uri = db.Column(db.String(2048), unique=True)  # ID + # [+ fragment]
    json_string = db.Column(db.UnicodeText())
    terms = db.relationship('TermCanvasAssoc')


class Curation(db.Model):
    __tablename__ = 'curation'
    id = db.Column(db.Integer, primary_key=True)
    # not unique=True: see Term (B-tree row size limit); deduped by crawler
    curation_uri = db.Column(db.UnicodeText())
    # ↑ ID + term + m.d.typ.[1]
    json_string = db.Column(db.UnicodeText())
    terms = db.relationship('TermCurationAssoc')
    # [1] the reason for storing each curation once per associated term is that
    #     depending on the search term their representation as a search result
    #     (e.g. thumbnail) is different
    #     furthermore the type of metadata (curation top level vs. canvas) is
    #     used to distinguish between those two kinds of search results


class CrawlLog(db.Model):
    __tablename__ = 'crawllog'
    log_id = db.Column(db.Integer(), autoincrement=True, primary_key=True)
    # datetime = db.Column(db.DateTime(timezone=True),
    #                      server_default=func.now())
    # ↓ saved as isoformat string to ease integration with JSONkeeper AS
    datetime = db.Column(db.UnicodeText())
    new_canvases = db.Column(db.Integer())


class FacetList(db.Model):
    __tablename__ = 'facetlist'
    id = db.Column(db.Integer(), autoincrement=True, primary_key=True)
    json_string = db.Column(db.UnicodeText())


class CanvasParentMap(db.Model):
    __tablename__ = 'canvasparentmap'
    id = db.Column(db.Integer(), autoincrement=True, primary_key=True)
    json_string = db.Column(db.UnicodeText())


class BotState(db.Model):
    __tablename__ = 'botstate'
    id = db.Column(db.Integer(), autoincrement=True, primary_key=True)
    bot_url = db.Column(db.String(2048), unique=True)
    waiting_job_id = db.Column(db.Integer())
    finished_canvases = db.Column(db.UnicodeText())


class PendingCuration(db.Model):
    """ Curations that could not be (completely) indexed and will be retried.
    """

    __tablename__ = 'pendingcuration'
    id = db.Column(db.Integer(), autoincrement=True, primary_key=True)
    curation_uri = db.Column(db.UnicodeText())
    activity_json = db.Column(db.UnicodeText())
    missing_json = db.Column(db.UnicodeText())
    attempts = db.Column(db.Integer())

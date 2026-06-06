import asyncio
import json
import logging
import os
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal

logging.basicConfig(level=logging.INFO)

import jellyfish
import oracledb
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse as _JSONResponse
from fastapi.staticfiles import StaticFiles

from rs_crew_deepface import DeepFaceAnalyzer


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    return str(o)


class JSONResponse(_JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
            default=_json_default,
        ).encode("utf-8")


load_dotenv()

app = FastAPI()
app.mount("/css", StaticFiles(directory="css"), name="css")
app.mount("/js",  StaticFiles(directory="js"),  name="js")

_deepface          = DeepFaceAnalyzer()
_deepface_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="deepface")

# ---------------------------------------------------------------------------
# Database connection
# ---------------------------------------------------------------------------

_conn = None


def _get_conn():
    global _conn
    if _conn is not None:
        return _conn
    conn = oracledb.connect(
        user=os.getenv("ORACLE_USER"),
        password=os.getenv("ORACLE_PASSWORD"),
        dsn=os.getenv("ORACLE_DSN"),
        config_dir=os.getenv("ORACLE_WALLET_DIR"),
        wallet_location=os.getenv("ORACLE_WALLET_DIR"),
        wallet_password=os.getenv("ORACLE_WALLET_PASSWORD"),
    )
    # Accent-insensitive + case-insensitive comparisons for every query in this session
    cur = conn.cursor()
    cur.execute("ALTER SESSION SET NLS_COMP=LINGUISTIC")
    cur.execute("ALTER SESSION SET NLS_SORT=BINARY_AI")
    cur.close()
    _conn = conn
    return _conn


def _oracle_query(sql: str, params: dict | None = None) -> list[dict]:
    global _conn

    def _run(conn):
        cur = conn.cursor()
        try:
            cur.execute(sql, params or {})
            cols = [c[0] for c in cur.description] if cur.description else []
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            cur.close()

    try:
        return _run(_get_conn())
    except (oracledb.InterfaceError, oracledb.DatabaseError) as e:
        if any(code in str(e) for code in ("DPY-1001", "DPY-4011")):
            logging.warning("Conexão perdida (%s), reconectando...", e)
            _conn = None
            return _run(_get_conn())
        raise


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clean(val) -> str:
    v = (str(val) if val is not None else "").strip()
    return "" if v in ("N/A", "") else v


def _read_lob(val) -> str:
    if val is None:
        return ""
    if hasattr(val, "read"):
        return val.read()
    return str(val)


def _resolve_gender(gender_llm, gender_api) -> str:
    for v in (str(gender_llm or "").strip().upper(), str(gender_api or "").strip().upper()):
        if v in ("MALE",   "M"): return "Male"
        if v in ("FEMALE", "F"): return "Female"
    return "Unknown"


def _extract_birthyear(row: dict):
    by = row.get("BIRTHYEAR")
    if by:
        try: return int(by)
        except (TypeError, ValueError): pass
    bd = row.get("BIRTHDATE")
    if bd is not None:
        try:
            return bd.year if hasattr(bd, "year") else int(str(bd)[:4])
        except (TypeError, ValueError): pass
    return None


def _chars_to_str(val) -> str:
    s = _clean(str(val) if val is not None else "")
    if not s:
        return ""
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return ", ".join(str(x).strip() for x in parsed if x)
    except (ValueError, TypeError):
        pass
    return s


def _nationality_from(row: dict, nat_col: str = "NATIONALITY") -> str:
    n = _clean(row.get(nat_col) or "")
    if not n:
        loc = _clean(row.get("BIRTHLOCATION") or "")
        if loc:
            n = loc.rsplit(",", 1)[-1].strip()
    return n


def _strip_accents(s: str) -> str:
    """'Lázaro' → 'Lazaro'"""
    return "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )


# ---------------------------------------------------------------------------
# Search across director / writer / cast tables
# ---------------------------------------------------------------------------

_JW_THRESHOLD = 0.82  # Jaro-Winkler similarity cutoff for phonetic fallback

_SOUNDEX_WHERE = """
    (SOUNDEX(REGEXP_SUBSTR({col}, '[^ ]+', 1, 1)) = SOUNDEX(:phon)
     OR SOUNDEX(REGEXP_SUBSTR({col}, '[^ ]+', 1, 2)) = SOUNDEX(:phon)
     OR SOUNDEX(REGEXP_SUBSTR({col}, '[^ ]+', 1, 3)) = SOUNDEX(:phon))
"""

_DIRECTOR_SELECT = """
    SELECT 'director'         AS SOURCE,
           d.DIRECTORID       AS PERSON_ID,
           d.NAME,
           o.PRIMARYIMAGEURL  AS PHOTO,
           d.GENDER           AS GENDER_LLM,
           o.GENDER           AS GENDER_API,
           d.NATIONALITY,
           o.BIRTHLOCATION,
           COUNT(md.MOVIEID)  AS MOVIE_COUNT
    FROM DIRECTOR d
    LEFT JOIN MOVIE_DIRECTOR md ON d.DIRECTORID = md.DIRECTORID
    LEFT JOIN OUTPUT_DIRECTOR o ON o.DIRECTORID = d.DIRECTORID
"""
_DIRECTOR_GROUP = "GROUP BY d.DIRECTORID, d.NAME, o.PRIMARYIMAGEURL, d.GENDER, o.GENDER, d.NATIONALITY, o.BIRTHLOCATION"

_WRITER_SELECT = """
    SELECT 'writer'           AS SOURCE,
           w.WRITERID         AS PERSON_ID,
           w.NAME,
           o.PRIMARYIMAGEURL  AS PHOTO,
           w.GENDER           AS GENDER_LLM,
           o.GENDER           AS GENDER_API,
           w.NATIONALITY,
           o.BIRTHLOCATION,
           COUNT(mw.MOVIEID)  AS MOVIE_COUNT
    FROM WRITER w
    LEFT JOIN MOVIE_WRITER mw ON w.WRITERID = mw.WRITERID
    LEFT JOIN OUTPUT_WRITER o ON o.WRITERID = w.WRITERID
"""
_WRITER_GROUP = "GROUP BY w.WRITERID, w.NAME, o.PRIMARYIMAGEURL, w.GENDER, o.GENDER, w.NATIONALITY, o.BIRTHLOCATION"

_CAST_SELECT = """
    SELECT 'cast'                      AS SOURCE,
           c.NCONST                   AS PERSON_ID,
           c.PRIMARYNAME              AS NAME,
           o.PRIMARYIMAGEURL          AS PHOTO,
           NULL                       AS GENDER_LLM,
           o.GENDER                   AS GENDER_API,
           NULL                       AS NATIONALITY,
           o.BIRTHLOCATION,
           COUNT(DISTINCT mc.IMDBID)  AS MOVIE_COUNT
    FROM CAST c
    LEFT JOIN MOVIE_CAST mc ON c.NCONST = mc.NCONST
                           AND mc.CATEGORY NOT IN ('director', 'writer')
    LEFT JOIN OUTPUT_CAST o ON o.NCONST = c.NCONST
"""
_CAST_GROUP = "GROUP BY c.NCONST, c.PRIMARYNAME, o.PRIMARYIMAGEURL, o.GENDER, o.BIRTHLOCATION"


def _jw_name_match(token: str, full_name: str) -> bool:
    """True if any word in full_name is Jaro-Winkler similar to token (accent-insensitive)."""
    t = _strip_accents(token.lower())
    return any(
        jellyfish.jaro_winkler_similarity(t, _strip_accents(w.lower())) >= _JW_THRESHOLD
        for w in full_name.split()
    )


def _search_like(q_like: str) -> list[dict]:
    # With NLS_COMP=LINGUISTIC + NLS_SORT=BINARY_AI the LIKE is accent+case insensitive
    dirs = _oracle_query(
        f"{_DIRECTOR_SELECT} WHERE d.NAME LIKE :q {_DIRECTOR_GROUP}",
        {"q": q_like},
    )
    wris = _oracle_query(
        f"{_WRITER_SELECT} WHERE w.NAME LIKE :q {_WRITER_GROUP}",
        {"q": q_like},
    )
    cast = _oracle_query(
        f"{_CAST_SELECT} WHERE c.PRIMARYNAME LIKE :q {_CAST_GROUP}",
        {"q": q_like},
    )
    return dirs + wris + cast


def _search_phonetic(phon: str) -> list[dict]:
    """SOUNDEX pre-filter in DB, Jaro-Winkler post-filter in Python."""
    dirs = _oracle_query(
        f"{_DIRECTOR_SELECT} WHERE {_SOUNDEX_WHERE.format(col='d.NAME')} {_DIRECTOR_GROUP}",
        {"phon": phon},
    )
    wris = _oracle_query(
        f"{_WRITER_SELECT} WHERE {_SOUNDEX_WHERE.format(col='w.NAME')} {_WRITER_GROUP}",
        {"phon": phon},
    )
    cast = _oracle_query(
        f"{_CAST_SELECT} WHERE {_SOUNDEX_WHERE.format(col='c.PRIMARYNAME')} {_CAST_GROUP}",
        {"phon": phon},
    )
    candidates = dirs + wris + cast
    return [r for r in candidates if _jw_name_match(phon, r.get("NAME") or "")]


def _consolidate_persons(rows: list[dict]) -> list[dict]:
    """Group search rows by PERSON_ID, merging roles from different tables."""
    seen: dict[str, dict] = {}
    order: list[str] = []

    for r in rows:
        pid = _clean(str(r.get("PERSON_ID") or ""))
        if not pid:
            continue

        if pid not in seen:
            seen[pid] = {
                "person_id":   pid,
                "name":        _clean(r.get("NAME") or ""),
                "photo":       _clean(r.get("PHOTO") or ""),
                "gender_llm":  r.get("GENDER_LLM"),
                "gender_api":  r.get("GENDER_API"),
                "nationality": _nationality_from(r),
                "roles":       [],
            }
            order.append(pid)

        entry = seen[pid]
        if not entry["photo"]:
            entry["photo"] = _clean(r.get("PHOTO") or "")
        if entry["gender_llm"] is None:
            entry["gender_llm"] = r.get("GENDER_LLM")
        if entry["gender_api"] is None:
            entry["gender_api"] = r.get("GENDER_API")
        if not entry["nationality"]:
            entry["nationality"] = _nationality_from(r)

        entry["roles"].append({
            "source":      r.get("SOURCE", ""),
            "movie_count": int(r.get("MOVIE_COUNT") or 0),
        })

    return [seen[pid] for pid in order]


def _do_search(query: str, page: int = 1, per_page: int = 20) -> tuple[list[dict], int, bool]:
    raw = query.strip()

    all_rows = _search_like(f"%{raw}%")
    phonetic  = False

    if not all_rows:
        # Phonetic fallback: SOUNDEX pre-filter + Jaro-Winkler on the last token (surname)
        phon     = raw.split()[-1] if raw.split() else raw
        all_rows = _search_phonetic(phon)
        phonetic = bool(all_rows)

    all_persons = _consolidate_persons(all_rows)
    all_persons.sort(key=lambda r: _strip_accents(r["name"]).upper())
    total  = len(all_persons)
    offset = (page - 1) * per_page
    return all_persons[offset:offset + per_page], total, phonetic


def _normalize_result(r: dict) -> dict:
    return {
        "person_id":   r["person_id"],
        "name":        r["name"],
        "photo":       r["photo"],
        "gender":      _resolve_gender(r.get("gender_llm"), r.get("gender_api")),
        "nationality": r["nationality"],
        "movie_count": sum(role["movie_count"] for role in r["roles"]),
        "roles":       r["roles"],
    }


# ---------------------------------------------------------------------------
# Person profile queries
# ---------------------------------------------------------------------------

def _profile_director(person_id: str) -> tuple[list[dict], list[dict]]:
    profile = _oracle_query("""
        SELECT d.DIRECTORID AS PERSON_ID, d.NAME,
               d.GENDER AS GENDER_LLM, d.RACE, d.NATIONALITY, d.ETHNICITY, d.RELIGION, d.BIRTHYEAR,
               o.PRIMARYIMAGEURL AS PHOTO, o.GENDER AS GENDER_API,
               o.BIRTHDATE, o.BIRTHLOCATION, o.BIOGRAPHY
        FROM DIRECTOR d
        LEFT JOIN OUTPUT_DIRECTOR o ON o.DIRECTORID = d.DIRECTORID
        WHERE d.DIRECTORID = :pid
    """, {"pid": person_id})

    movies = _oracle_query("""
        SELECT m.MOVIEID, m.IMDBID, m.TITLE, m.YEAR, m.GENRE, m.POSTER, m.IMDBRATING,
               'Director' AS CATEGORY, NULL AS JOB, NULL AS CHARACTERS
        FROM MOVIE_IMDB m
        JOIN MOVIE_DIRECTOR md ON m.MOVIEID = md.MOVIEID
        WHERE md.DIRECTORID = :pid
        ORDER BY m.YEAR DESC NULLS LAST, m.TITLE
    """, {"pid": person_id})

    return profile, movies


def _profile_writer(person_id: str) -> tuple[list[dict], list[dict]]:
    profile = _oracle_query("""
        SELECT w.WRITERID AS PERSON_ID, w.NAME,
               w.GENDER AS GENDER_LLM, w.RACE, w.NATIONALITY, w.ETHNICITY, w.RELIGION, w.BIRTHYEAR,
               o.PRIMARYIMAGEURL AS PHOTO, o.GENDER AS GENDER_API,
               o.BIRTHDATE, o.BIRTHLOCATION, o.BIOGRAPHY
        FROM WRITER w
        LEFT JOIN OUTPUT_WRITER o ON o.WRITERID = w.WRITERID
        WHERE w.WRITERID = :pid
    """, {"pid": person_id})

    movies = _oracle_query("""
        SELECT m.MOVIEID, m.IMDBID, m.TITLE, m.YEAR, m.GENRE, m.POSTER, m.IMDBRATING,
               'Writer' AS CATEGORY, NULL AS JOB, NULL AS CHARACTERS
        FROM MOVIE_IMDB m
        JOIN MOVIE_WRITER mw ON m.MOVIEID = mw.MOVIEID
        WHERE mw.WRITERID = :pid
        ORDER BY m.YEAR DESC NULLS LAST, m.TITLE
    """, {"pid": person_id})

    return profile, movies


def _profile_cast(person_id: str) -> tuple[list[dict], list[dict]]:
    profile = _oracle_query("""
        SELECT c.NCONST AS PERSON_ID, c.PRIMARYNAME AS NAME,
               c.BIRTHYEAR,
               NULL AS GENDER_LLM, NULL AS RACE, NULL AS NATIONALITY,
               NULL AS ETHNICITY,  NULL AS RELIGION,
               o.PRIMARYIMAGEURL AS PHOTO, o.GENDER AS GENDER_API,
               o.BIRTHDATE, o.BIRTHLOCATION, o.BIOGRAPHY
        FROM CAST c
        LEFT JOIN OUTPUT_CAST o ON o.NCONST = c.NCONST
        WHERE c.NCONST = :pid
    """, {"pid": person_id})

    movies = _oracle_query("""
        SELECT m.MOVIEID, m.IMDBID, m.TITLE, m.YEAR, m.GENRE, m.POSTER, m.IMDBRATING,
               mc.CATEGORY, mc.JOB, mc.CHARACTERS
        FROM MOVIE_CAST mc
        JOIN MOVIE_IMDB m ON LOWER(m.IMDBID) = LOWER(mc.IMDBID)
        WHERE mc.NCONST = :pid
          AND mc.CATEGORY NOT IN ('director', 'writer')
        ORDER BY m.YEAR DESC NULLS LAST, mc.ORDERING
    """, {"pid": person_id})

    return profile, movies


def _build_profile(r: dict, source: str) -> dict:
    birthyear = _extract_birthyear(r)
    age       = (datetime.now().year - birthyear) if birthyear else None
    return {
        "person_id":     _clean(str(r.get("PERSON_ID") or "")),
        "name":          _clean(r.get("NAME") or ""),
        "source":        source,
        "gender":        _resolve_gender(r.get("GENDER_LLM"), r.get("GENDER_API")),
        "race":          _clean(r.get("RACE") or ""),
        "nationality":   _nationality_from(r),
        "ethnicity":     _clean(r.get("ETHNICITY") or ""),
        "religion":      _clean(r.get("RELIGION") or ""),
        "photo":         _clean(r.get("PHOTO") or ""),
        "birthdate":     _clean(r.get("BIRTHDATE") or ""),
        "birthlocation": _clean(r.get("BIRTHLOCATION") or ""),
        "biography":     _clean(_read_lob(r.get("BIOGRAPHY"))),
        "birthyear":     birthyear,
        "age":           age,
    }


def _consolidate_movies(movie_rows: list[dict], sort: bool = False) -> list[dict]:
    """Merge multiple roles for the same movie (MOVIEID) into one row."""
    consolidated: dict[str, dict] = {}
    order: list[str] = []

    for m in movie_rows:
        mid = _clean(str(m.get("MOVIEID") or ""))
        if not mid:
            continue
        if mid not in consolidated:
            imdb_score = _clean(m.get("IMDBRATING") or "")
            consolidated[mid] = {
                "movieid":  mid,
                "imdb_id":  _clean(m.get("IMDBID") or "").lower(),
                "title":    _clean(m.get("TITLE") or ""),
                "year":     _clean(m.get("YEAR") or ""),
                "genre":    _clean(m.get("GENRE") or ""),
                "poster":   _clean(m.get("POSTER") or ""),
                "imdb":     f"{float(imdb_score):.1f}" if imdb_score else "",
                "_roles":   [],
                "_chars":   [],
            }
            order.append(mid)

        entry = consolidated[mid]
        cat   = _clean(m.get("CATEGORY") or "")
        job   = _clean(m.get("JOB") or "")
        role  = " · ".join(filter(None, [cat, job]))
        if role and role.lower() not in (r.lower() for r in entry["_roles"]):
            entry["_roles"].append(role)

        chars = _chars_to_str(m.get("CHARACTERS"))
        if chars and chars not in entry["_chars"]:
            entry["_chars"].append(chars)

    if sort:
        def _key(mid):
            e = consolidated[mid]
            try:
                yr = -int(e["year"]) if e["year"] else 0
            except ValueError:
                yr = 0
            return (yr, e["title"].upper())
        order.sort(key=_key)

    movies = []
    for mid in order:
        entry = consolidated[mid]
        entry["category"]   = " / ".join(entry.pop("_roles"))
        entry["characters"] = ", ".join(entry.pop("_chars"))
        movies.append(entry)

    return movies


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/")
async def index():
    return FileResponse("index.html")


@app.get("/status")
async def status():
    return JSONResponse({"status": "ok"})


@app.get("/search")
async def search(q: str = "", page: int = 1, per_page: int = 20):
    if not q.strip():
        return JSONResponse({"total": 0, "page": 1, "per_page": per_page, "phonetic": False, "persons": []})

    page_items, total, phonetic = _do_search(q, page, per_page)
    return JSONResponse({
        "total":    total,
        "page":     page,
        "per_page": per_page,
        "phonetic": phonetic,
        "persons":  [_normalize_result(r) for r in page_items],
    })


@app.get("/profile/{person_id}")
async def person_profile(person_id: str):
    """Merged profile + filmography from all tables where this person_id appears."""
    all_movie_rows: list[dict] = []
    profile_data: dict | None  = None
    sources: list[str]         = []

    try:
        dir_profile, dir_movies = _profile_director(person_id)
        if dir_profile:
            profile_data = _build_profile(dir_profile[0], "director")
            sources.append("director")
            all_movie_rows.extend(dir_movies)

        wri_profile, wri_movies = _profile_writer(person_id)
        if wri_profile:
            wr = wri_profile[0]
            if profile_data is None:
                profile_data = _build_profile(wr, "writer")
            else:
                # Enrich with writer demographics when director had blanks
                for field, src_val in [
                    ("photo",       _clean(wr.get("PHOTO") or "")),
                    ("race",        _clean(wr.get("RACE") or "")),
                    ("nationality", _nationality_from(wr)),
                    ("ethnicity",   _clean(wr.get("ETHNICITY") or "")),
                    ("religion",    _clean(wr.get("RELIGION") or "")),
                    ("biography",   _clean(_read_lob(wr.get("BIOGRAPHY")))),
                ]:
                    if not profile_data[field] and src_val:
                        profile_data[field] = src_val
            sources.append("writer")
            all_movie_rows.extend(wri_movies)

        cast_profile, cast_movies = _profile_cast(person_id)
        if cast_profile:
            cr = cast_profile[0]
            if profile_data is None:
                profile_data = _build_profile(cr, "cast")
            else:
                for field, src_val in [
                    ("photo",     _clean(cr.get("PHOTO") or "")),
                    ("biography", _clean(_read_lob(cr.get("BIOGRAPHY")))),
                ]:
                    if not profile_data[field] and src_val:
                        profile_data[field] = src_val
            sources.append("cast")
            all_movie_rows.extend(cast_movies)

    except oracledb.DatabaseError:
        return JSONResponse({})

    if profile_data is None:
        return JSONResponse({})

    profile_data["source"] = sources[0] if len(sources) == 1 else sources

    return JSONResponse({
        "profile": profile_data,
        "movies":  _consolidate_movies(all_movie_rows, sort=True),
    })


_DIRECTOR_MOVIE_IDS = "SELECT md.MOVIEID FROM MOVIE_DIRECTOR md WHERE md.DIRECTORID = :pid"
_WRITER_MOVIE_IDS   = "SELECT mw.MOVIEID FROM MOVIE_WRITER   mw WHERE mw.WRITERID   = :pid"
_CAST_MOVIE_IDS     = """
    SELECT m.MOVIEID FROM MOVIE_IMDB m
    JOIN MOVIE_CAST mc ON LOWER(m.IMDBID) = LOWER(mc.IMDBID)
    WHERE mc.NCONST = :pid
      AND mc.CATEGORY NOT IN ('director', 'writer')
"""


def _role_rating_stats(movie_ids_sql: str, person_id: str) -> dict | None:
    stats = _oracle_query(f"""
        SELECT COUNT(r.RATING)      AS TOTAL,
               AVG(r.RATING)        AS AVG_RATING,
               STDDEV_POP(r.RATING) AS STD_RATING
        FROM USER_MOVIE_RATING r
        WHERE r.MOVIEID IN ({movie_ids_sql})
    """, {"pid": person_id})

    if not stats or not stats[0]["TOTAL"]:
        return None

    row   = stats[0]
    total = int(row["TOTAL"])
    avg   = round(float(row["AVG_RATING"]), 2)
    std   = round(float(row["STD_RATING"]), 2)

    hist_rows = _oracle_query(f"""
        SELECT ROUND(r.RATING * 2) / 2 AS BUCKET, COUNT(*) AS CNT
        FROM USER_MOVIE_RATING r
        WHERE r.MOVIEID IN ({movie_ids_sql})
        GROUP BY ROUND(r.RATING * 2) / 2
        ORDER BY BUCKET
    """, {"pid": person_id})

    bins = {f"{i / 2:.1f}": 0 for i in range(0, 11)}
    for h in hist_rows:
        key = f"{float(h['BUCKET']):.1f}"
        if key in bins:
            bins[key] = int(h["CNT"])

    return {
        "total":     total,
        "avg":       avg,
        "std":       std,
        "histogram": [{"rating": k, "count": v} for k, v in bins.items()],
    }


@app.get("/ratings/{person_id}")
async def person_ratings(person_id: str):
    """Histogram + stats split by role (director / writer / cast)."""
    result: dict = {}

    d = _role_rating_stats(_DIRECTOR_MOVIE_IDS, person_id)
    if d: result["director"] = d

    w = _role_rating_stats(_WRITER_MOVIE_IDS, person_id)
    if w: result["writer"] = w

    c = _role_rating_stats(_CAST_MOVIE_IDS, person_id)
    if c: result["cast"] = c

    return JSONResponse(result)


@app.get("/deepface")
async def deepface_analyze(url: str = ""):
    """Run DeepFace analysis on a photo URL. Returns age/gender/emotion/race or null."""
    if not url:
        return JSONResponse(None)
    loop = asyncio.get_running_loop()
    try:
        result = await asyncio.wait_for(
            loop.run_in_executor(_deepface_executor, _deepface.analyze, url),
            timeout=60.0,
        )
    except asyncio.TimeoutError:
        logging.warning("DeepFace timed out for %s", url)
        result = None
    return JSONResponse(result)


@app.get("/person/{source}/{person_id}")
async def person_detail(source: str, person_id: str):
    src = source.lower()

    try:
        if src == "director":
            profile_rows, movie_rows = _profile_director(person_id)
        elif src == "writer":
            profile_rows, movie_rows = _profile_writer(person_id)
        elif src == "cast":
            profile_rows, movie_rows = _profile_cast(person_id)
        else:
            return JSONResponse({})
    except oracledb.DatabaseError:
        return JSONResponse({})

    if not profile_rows:
        return JSONResponse({})

    return JSONResponse({
        "profile": _build_profile(profile_rows[0], src),
        "movies":  _consolidate_movies(movie_rows),
    })

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify, session, render_template_string, make_response

try:
    import pymysql
    from pymysql.cursors import DictCursor
    _MYSQL_DRIVER = "pymysql"
except ImportError:
    pymysql = None
    DictCursor = None
    _MYSQL_DRIVER = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "busco_secret_key_luisernesto95_v9_blitz")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc_iso():
    return _utc_now().isoformat()


@app.before_request
def _configure_session_cookie_security():
    is_https = (
        request.is_secure
        or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        or request.headers.get("X-Forwarded-Ssl", "").lower() == "on"
    )
    app.config["SESSION_COOKIE_SECURE"] = bool(is_https)
    if session.get("user_id"):
        session.permanent = True
        session.modified = True


def _no_cache_json(payload: dict, status: int = 200):
    resp = make_response(jsonify(payload), status)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["Vary"] = "Cookie, Authorization"
    return resp


# ================= CONFIGURACIÓN DESPLIEGUE & BASE DE DATOS =================
KEEPALIVE_URL = os.environ.get("KEEPALIVE_URL", "").strip()
KEEPALIVE_INTERVAL_SEC = int(os.environ.get("KEEPALIVE_INTERVAL_SEC", "240"))

DB_MODE = os.environ.get("DB_MODE", "auto").strip().lower()
MYSQL_HOST = os.environ.get("MYSQL_HOST", "sql5.freesqldatabase.com").strip()
MYSQL_PORT = int(os.environ.get("MYSQL_PORT", "3306"))
MYSQL_DB = os.environ.get("MYSQL_DB", "sql5841836").strip()
MYSQL_USER = os.environ.get("MYSQL_USER", "sql5841836").strip()
MYSQL_PASSWORD = os.environ.get("MYSQL_PASSWORD", "hjwuxHlaZK").strip()

DEFAULT_BASE_DIR = "/storage/emulated/0/Download" if os.path.exists("/storage/emulated/0/Download") else "."
DB_NAME = os.environ.get("DB_PATH") or os.path.join(DEFAULT_BASE_DIR, "busco_v9.db")
os.makedirs(os.path.dirname(os.path.abspath(DB_NAME)), exist_ok=True)

_LAST_MYSQL_ERROR = ""

# ================= CONFIGURACIÓN IA (TECHDEV) =================
AI_BASE_URL = os.environ.get("AI_BASE_URL", "https://gateway.techdev.cu/v1")
AI_API_KEY = os.environ.get("AI_API_KEY", "sk-rt-09f4e93b98d2c3cdc732a1eb55c1cbec4fabb29fe16c233ecf5ec55afddd25d0")
AI_MODEL = os.environ.get("AI_MODEL", "techdev")


def ask_techdev_ai(prompt: str, system_prompt: str = "Eres TechDev, un asistente de IA amigable, útil y conciso en español.") -> dict:
    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {AI_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            content = (
                parsed.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            return {"ok": True, "reply": content}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return {"ok": False, "error": f"HTTP {e.code}: {err_body[:200]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ================= CAPA DE BASE DE DATOS (MYSQL + SQLITE) =================
class _DBCursorWrapper:
    def __init__(self, cur, is_mysql: bool):
        self._cur = cur
        self._is_mysql = is_mysql

    @property
    def lastrowid(self):
        return getattr(self._cur, "lastrowid", None)

    def execute(self, sql: str, params=()):
        q = sql.replace("?", "%s") if self._is_mysql else sql
        self._cur.execute(q, params)
        return self

    def fetchone(self):
        row = self._cur.fetchone()
        return dict(row) if (self._is_mysql and row is not None and not isinstance(row, dict)) else row

    def fetchall(self):
        rows = self._cur.fetchall()
        if not self._is_mysql:
            return rows
        return [dict(r) if not isinstance(r, dict) else r for r in rows]


class _DBConnectionWrapper:
    def __init__(self, raw_conn, is_mysql: bool):
        self._conn = raw_conn
        self.is_mysql = is_mysql

    def cursor(self):
        if self.is_mysql:
            try:
                self._conn.ping()
            except Exception:
                try:
                    self._conn = _connect_mysql()
                except Exception:
                    pass
            return _DBCursorWrapper(self._conn.cursor(DictCursor), True)
        return _DBCursorWrapper(self._conn.cursor(), False)

    def execute(self, sql: str, params=()):
        cur = self.cursor()
        return cur.execute(sql, params)

    def commit(self):
        self._conn.commit()

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


_ACTIVE_BACKEND = "mysql" if DB_MODE == "mysql" else "sqlite"


def _connect_mysql():
    global _LAST_MYSQL_ERROR
    if not _MYSQL_DRIVER or not pymysql:
        _LAST_MYSQL_ERROR = "Driver pymysql no instalado. Ejecuta: pip install pymysql"
        raise RuntimeError(_LAST_MYSQL_ERROR)
    try:
        conn = pymysql.connect(
            host=MYSQL_HOST,
            port=MYSQL_PORT,
            user=MYSQL_USER,
            password=MYSQL_PASSWORD,
            database=MYSQL_DB,
            charset="utf8mb4",
            connect_timeout=10,
            read_timeout=15,
            write_timeout=15,
            autocommit=False,
        )
        _LAST_MYSQL_ERROR = ""
        return conn
    except Exception as e:
        _LAST_MYSQL_ERROR = str(e)
        raise


def get_db():
    global _ACTIVE_BACKEND
    if DB_MODE == "mysql":
        raw = _connect_mysql()
        _ACTIVE_BACKEND = "mysql"
        return _DBConnectionWrapper(raw, True)

    if DB_MODE == "auto":
        try:
            raw = _connect_mysql()
            _ACTIVE_BACKEND = "mysql"
            return _DBConnectionWrapper(raw, True)
        except Exception as e:
            print(f"[DB] MySQL no disponible ({e}), usando SQLite en {DB_NAME}")

    _ACTIVE_BACKEND = "sqlite"
    conn = sqlite3.connect(DB_NAME, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return _DBConnectionWrapper(conn, False)


def _insert_user_returning_id(conn, values_tuple):
    cur = conn.execute(
        '''INSERT INTO users
           (full_name, username, email, password, role, banned, gender, age, province, municipality, joined_at, last_seen)
           VALUES (?, ?, ?, ?, 'Usuario', 0, ?, ?, ?, ?, ?, ?)''',
        values_tuple,
    )
    if conn.is_mysql:
        row = conn.execute("SELECT LAST_INSERT_ID() AS id").fetchone()
        return row["id"]
    return cur.lastrowid


def purge_expired_stories(conn=None):
    own_conn = False
    if conn is None:
        conn = get_db()
        own_conn = True
    try:
        now_iso = _utc_iso()
        expired_ids = [r["id"] for r in conn.execute("SELECT id FROM stories WHERE expires_at <= ?", (now_iso,)).fetchall()]
        if expired_ids:
            placeholders = ",".join("?" for _ in expired_ids)
            conn.execute(f"DELETE FROM story_views WHERE story_id IN ({placeholders})", expired_ids)
            conn.execute(f"DELETE FROM story_reactions WHERE story_id IN ({placeholders})", expired_ids)
            conn.execute(f"DELETE FROM stories WHERE id IN ({placeholders})", expired_ids)
            conn.commit()
    finally:
        if own_conn:
            conn.close()


def init_db():
    conn = get_db()
    c = conn.cursor()
    if conn.is_mysql:
        pk = "INT NOT NULL AUTO_INCREMENT PRIMARY KEY"
        txt_long = "LONGTEXT"
        ts_default = "TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP"
    else:
        pk = "INTEGER PRIMARY KEY AUTOINCREMENT"
        txt_long = "TEXT"
        ts_default = "DATETIME DEFAULT CURRENT_TIMESTAMP"

    statements = [
        f'''CREATE TABLE IF NOT EXISTS users (
            id {pk},
            full_name VARCHAR(160) NOT NULL,
            username VARCHAR(80) UNIQUE NOT NULL,
            email VARCHAR(160) UNIQUE NOT NULL,
            password VARCHAR(200) NOT NULL,
            role VARCHAR(40) DEFAULT 'Usuario',
            banned INT DEFAULT 0,
            kicked_until DATETIME NULL,
            gender VARCHAR(40) NULL,
            age INT NULL,
            province VARCHAR(100) NULL,
            municipality VARCHAR(120) NULL,
            avatar {txt_long},
            cover {txt_long},
            joined_at VARCHAR(60) NULL,
            last_seen VARCHAR(60) NULL
        )''',
        f'''CREATE TABLE IF NOT EXISTS posts (
            id {pk},
            user_id INT NOT NULL,
            content {txt_long} NOT NULL,
            image_thumb {txt_long},
            image_fit VARCHAR(20) DEFAULT 'fit',
            shared_from VARCHAR(120) DEFAULT '',
            likes INT DEFAULT 0,
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS post_views (
            id {pk},
            post_id INT NOT NULL,
            user_id INT NOT NULL,
            viewed_at VARCHAR(60) NULL,
            UNIQUE(post_id, user_id)
        )''',
        f'''CREATE TABLE IF NOT EXISTS saved_posts (
            id {pk},
            user_id INT NOT NULL,
            post_id INT NOT NULL,
            UNIQUE(user_id, post_id)
        )''',
        f'''CREATE TABLE IF NOT EXISTS post_reactions (
            id {pk},
            post_id INT NOT NULL,
            user_id INT NOT NULL,
            reaction VARCHAR(30) NOT NULL,
            created_at {ts_default},
            UNIQUE(post_id, user_id)
        )''',
        f'''CREATE TABLE IF NOT EXISTS comments (
            id {pk},
            post_id INT NOT NULL,
            user_id INT NOT NULL,
            parent_id INT NULL,
            body {txt_long} NOT NULL,
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS reports (
            id {pk},
            post_id INT NOT NULL,
            reporter_id INT NOT NULL,
            reason VARCHAR(255) NOT NULL,
            status VARCHAR(30) DEFAULT 'pendiente',
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS stories (
            id {pk},
            user_id INT NOT NULL,
            text_content {txt_long},
            image_data {txt_long},
            image_fit VARCHAR(20) DEFAULT 'fit',
            created_at VARCHAR(60) NULL,
            expires_at VARCHAR(60) NOT NULL
        )''',
        f'''CREATE TABLE IF NOT EXISTS story_views (
            id {pk},
            story_id INT NOT NULL,
            user_id INT NOT NULL,
            viewed_at VARCHAR(60) NULL,
            UNIQUE(story_id, user_id)
        )''',
        f'''CREATE TABLE IF NOT EXISTS story_reactions (
            id {pk},
            story_id INT NOT NULL,
            user_id INT NOT NULL,
            reaction VARCHAR(30) NOT NULL,
            created_at {ts_default},
            UNIQUE(story_id, user_id)
        )''',
        f'''CREATE TABLE IF NOT EXISTS friendships (
            id {pk},
            sender_id INT NOT NULL,
            receiver_id INT NOT NULL,
            status VARCHAR(30) DEFAULT 'pending',
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS chat_sessions (
            id {pk},
            user_a INT NOT NULL,
            user_b INT NOT NULL,
            closed_by_user_id INT DEFAULT 0,
            closed_at VARCHAR(60) NULL
        )''',
        f'''CREATE TABLE IF NOT EXISTS messages (
            id {pk},
            sender_id INT NOT NULL,
            receiver_id INT NOT NULL,
            body {txt_long},
            image_thumb {txt_long},
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS notifications (
            id {pk},
            user_id INT NOT NULL,
            actor_id INT NOT NULL,
            kind VARCHAR(40) NOT NULL,
            post_id INT NULL,
            message_id INT NULL,
            body VARCHAR(255) DEFAULT '',
            is_read INT DEFAULT 0,
            created_at {ts_default}
        )''',
        f'''CREATE TABLE IF NOT EXISTS message_reactions (
            id {pk},
            message_id INT NOT NULL,
            user_id INT NOT NULL,
            reaction VARCHAR(30) NOT NULL,
            created_at {ts_default},
            UNIQUE(message_id, user_id)
        )''',
    ]

    for sql in statements:
        try:
            c.execute(sql)
            conn.commit()
        except Exception as e:
            print(f"[INIT_DB] Error creando tabla: {e}")
            if conn.is_mysql:
                try:
                    conn._conn.rollback()
                except Exception:
                    pass

    for alter_sql in [
        "ALTER TABLE posts ADD COLUMN image_fit VARCHAR(20) DEFAULT 'fit'",
        "ALTER TABLE stories ADD COLUMN image_fit VARCHAR(20) DEFAULT 'fit'",
    ]:
        try:
            c.execute(alter_sql)
            conn.commit()
        except Exception:
            if conn.is_mysql:
                try:
                    conn._conn.rollback()
                except Exception:
                    pass

    try:
        admin_email = "luisernestorb95@gmail.com"
        existing_admin = c.execute(
            "SELECT id FROM users WHERE LOWER(email) = ?",
            (admin_email.lower(),),
        ).fetchone()
        now_iso = _utc_iso()

        if not existing_admin:
            admin_id = _insert_user_returning_id(
                conn,
                (
                    "ঔ𝕷𝖚𝖎𝖘 𝕰𝖗𝖓𝖊𝖘𝖙𝖔ツ",
                    "luisernesto95",
                    admin_email,
                    "Luisito1995*",
                    "Masculino",
                    31,
                    "La Habana",
                    "Plaza de la Revolución",
                    "28 nov. 2026",
                    now_iso,
                ),
            )
            conn.commit()
            has_posts = c.execute("SELECT COUNT(*) AS cnt FROM posts").fetchone()
            if not has_posts or int(has_posts["cnt"]) == 0:
                c.execute(
                    '''INSERT INTO posts (user_id, content, image_fit, likes)
                       VALUES (?, ?, 'fit', ?)''',
                    (
                        admin_id,
                        "Bienvenido a Busco. Publica libremente, reacciona, guarda tus posts favoritos y usa el chat privado.",
                        1,
                    ),
                )
                conn.commit()
        else:
            c.execute(
                '''UPDATE users
                   SET full_name = ?, password = ?, role = 'Administrador', banned = 0
                   WHERE id = ?''',
                ("ঔ𝕷𝖚𝖎𝖘 𝕰𝖗𝖓𝖊𝖘𝖙𝖔ツ", "Luisito1995*", existing_admin["id"]),
            )
            conn.commit()
    except Exception as e:
        print(f"[INIT_DB] Error configurando usuario admin/post inicial: {e}")
        if conn.is_mysql:
            try:
                conn._conn.rollback()
            except Exception:
                pass

    try:
        purge_expired_stories(conn)
    except Exception as e:
        print(f"[INIT_DB] Error limpiando historias expiradas: {e}")
        if conn.is_mysql:
            try:
                conn._conn.rollback()
            except Exception:
                pass

    conn.close()


try:
    init_db()
except Exception as _init_err:
    print(f"[INIT_DB] Advertencia al iniciar tablas: {_init_err}")


def _story_cleaner_loop():
    while True:
        time.sleep(300)
        try:
            purge_expired_stories()
        except Exception:
            pass


def _keepalive_loop():
    port = int(os.environ.get("PORT", 5000))
    while True:
        time.sleep(max(30, KEEPALIVE_INTERVAL_SEC))
        target = KEEPALIVE_URL or f"http://127.0.0.1:{port}/health"
        try:
            req = urllib.request.Request(target, headers={"User-Agent": "Busco-KeepAlive/1.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                resp.read()
        except Exception:
            pass


threading.Thread(target=_story_cleaner_loop, daemon=True).start()
threading.Thread(target=_keepalive_loop, daemon=True).start()


def pair_key(a, b):
    return (min(a, b), max(a, b))


def compute_user_rankings(conn):
    users = conn.execute("SELECT id, role FROM users WHERE banned = 0").fetchall()
    posts_cnt = {r["user_id"]: r["c"] for r in conn.execute("SELECT user_id, COUNT(*) AS c FROM posts GROUP BY user_id").fetchall()}
    post_rx_cnt = {
        r["user_id"]: r["c"]
        for r in conn.execute(
            "SELECT p.user_id, COUNT(pr.id) AS c FROM post_reactions pr JOIN posts p ON pr.post_id = p.id GROUP BY p.user_id"
        ).fetchall()
    }
    post_cm_cnt = {
        r["user_id"]: r["c"]
        for r in conn.execute(
            "SELECT p.user_id, COUNT(c.id) AS c FROM comments c JOIN posts p ON c.post_id = p.id WHERE c.user_id != p.user_id GROUP BY p.user_id"
        ).fetchall()
    }
    post_vw_cnt = {
        r["user_id"]: r["c"]
        for r in conn.execute(
            "SELECT p.user_id, COUNT(pv.id) AS c FROM post_views pv JOIN posts p ON pv.post_id = p.id WHERE pv.user_id != p.user_id GROUP BY p.user_id"
        ).fetchall()
    }
    stories_cnt = {r["user_id"]: r["c"] for r in conn.execute("SELECT user_id, COUNT(*) AS c FROM stories GROUP BY user_id").fetchall()}
    story_rx_cnt = {
        r["user_id"]: r["c"]
        for r in conn.execute(
            "SELECT s.user_id, COUNT(sr.id) AS c FROM story_reactions sr JOIN stories s ON sr.story_id = s.id GROUP BY s.user_id"
        ).fetchall()
    }

    scored = []
    for u in users:
        uid = u["id"]
        p_c = int(posts_cnt.get(uid, 0))
        rx_c = int(post_rx_cnt.get(uid, 0)) + int(story_rx_cnt.get(uid, 0))
        cm_c = int(post_cm_cnt.get(uid, 0))
        vw_c = int(post_vw_cnt.get(uid, 0))
        st_c = int(stories_cnt.get(uid, 0))
        pts = (p_c * 10) + (rx_c * 3) + (cm_c * 2) + (vw_c * 1) + (st_c * 4)
        scored.append({
            "user_id": uid,
            "role": u["role"],
            "points": pts,
            "posts_count": p_c,
            "reactions_count": rx_c,
            "comments_count": cm_c,
            "views_count": vw_c,
        })

    scored.sort(key=lambda x: (-x["points"], -x["reactions_count"], -x["posts_count"], x["user_id"]))

    rank_map = {}
    for idx, item in enumerate(scored, start=1):
        pts = item["points"]
        if item["role"] == "Administrador":
            tier = "admin"
            tier_name = "Administrador"
        elif idx == 1 and pts >= 50:
            tier = "leyenda"
            tier_name = "Top #1 Leyenda"
        elif pts >= 150 or (idx <= 3 and pts >= 60):
            tier = "diamante"
            tier_name = "Diamante"
        elif pts >= 75:
            tier = "esmeralda"
            tier_name = "Esmeralda"
        elif pts >= 35:
            tier = "rubi"
            tier_name = "Rubí"
        elif pts >= 15:
            tier = "oro"
            tier_name = "Oro"
        elif pts >= 5:
            tier = "bronce"
            tier_name = "Bronce"
        else:
            tier = "novato"
            tier_name = "Nuevo"

        item["rank_pos"] = idx
        item["rank_tier"] = tier
        item["rank_name"] = tier_name
        rank_map[item["user_id"]] = item

    return rank_map, scored


# ================= RUTAS API =================
@app.route("/")
def index():
    resp = make_response(render_template_string(HTML_TEMPLATE))
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Vary"] = "Cookie"
    return resp


@app.route("/health")
def health():
    conn = None
    try:
        conn = get_db()
        conn.execute("SELECT 1").fetchone()
        return jsonify({
            "status": "ok",
            "db_backend": _ACTIVE_BACKEND,
            "db_name": MYSQL_DB if conn.is_mysql else DB_NAME,
            "mysql_last_error": _LAST_MYSQL_ERROR,
        }), 200
    except Exception as e:
        return jsonify({
            "status": "error",
            "detail": str(e),
            "mysql_last_error": _LAST_MYSQL_ERROR,
        }), 500
    finally:
        if conn:
            conn.close()


@app.route("/api/ai/assist", methods=["POST"])
def api_ai_assist():
    if not session.get("user_id"):
        return jsonify({"ok": False, "error": "No autenticado."}), 401
    data = request.json or {}
    prompt = (data.get("prompt") or "").strip()
    mode = (data.get("mode") or "post").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Escribe un texto o idea primero."}), 400

    if mode == "chatbot":
        system_msg = "Eres TechDev, un asistente de inteligencia artificial amigable, simpático y servicial dentro de la red social Busco. Responde en español de forma clara, cercana y útil."
    elif mode == "post":
        system_msg = "Eres un asistente de red social en español. Mejora, ordena o redacta publicaciones cortas, claras y naturales a partir de la idea del usuario. Devuelve solo el texto final listo para publicar."
    elif mode == "chat":
        system_msg = "Eres un asistente rápido dentro de un chat privado en español. Sugiere una respuesta breve, natural y útil según el contexto o borrador del usuario. Devuelve solo el mensaje sugerido."
    elif mode == "search":
        system_msg = "Eres un asistente de búsqueda en una red social y comunidad en español. A partir de la consulta del usuario, devuelve una palabra clave o frase corta de búsqueda (máximo 3 palabras, sin comillas ni puntuación extra)."
    else:
        system_msg = "Eres TechDev, un asistente útil y conciso en español."

    result = ask_techdev_ai(prompt, system_prompt=system_msg)
    return jsonify(result), (200 if result.get("ok") else 502)


@app.route("/api/register", methods=["POST"])
def register():
    data = request.json or {}
    full_name = data.get("full_name", "").strip()
    username = data.get("username", "").strip().lstrip("@").lower()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "").strip()
    gender = data.get("gender", "")
    age = data.get("age", 18)
    province = data.get("province", "")
    municipality = data.get("municipality", "")

    if not all([full_name, username, email, password, province, municipality]):
        return jsonify({"ok": False, "error": "Completa todos los campos obligatorios."}), 400

    if email == "luisernestorb95@gmail.com" or username == "luisernesto95":
        return jsonify({"ok": False, "error": "Ese correo o @usuario está reservado."}), 400

    conn = get_db()
    try:
        now = _utc_iso()
        joined_str = datetime.now().strftime("%d %b. %Y")
        new_id = _insert_user_returning_id(
            conn,
            (full_name, username, email, password, gender, age, province, municipality, joined_str, now),
        )
        conn.commit()
        session.clear()
        session.permanent = True
        session["user_id"] = int(new_id)
        session.modified = True
        return _no_cache_json({"ok": True, "user_id": int(new_id)})
    except Exception as e:
        if conn.is_mysql:
            try:
                conn._conn.rollback()
            except Exception:
                pass
        if isinstance(e, sqlite3.IntegrityError) or "unique" in str(e).lower() or "duplicate" in str(e).lower():
            return jsonify({"ok": False, "error": "El correo o @usuario ya está registrado."}), 400
        return jsonify({"ok": False, "error": "Error al registrar usuario."}), 500
    finally:
        conn.close()


@app.route("/api/login", methods=["POST"])
def login():
    data = request.json or {}
    identifier = data.get("identifier", "").strip()
    password = data.get("password", "").strip()

    if not identifier or not password:
        return jsonify({"ok": False, "error": "Ingresa tu usuario o correo y tu contraseña."}), 400

    clean_user = identifier.lstrip("@").lower()
    clean_email = identifier.lower()

    conn = get_db()
    try:
        user = conn.execute(
            '''SELECT * FROM users
               WHERE (LOWER(email) = ? OR LOWER(username) = ?) AND password = ?''',
            (clean_email, clean_user, password),
        ).fetchone()

        if not user:
            return jsonify({"ok": False, "error": "Usuario/correo o contraseña incorrectos."}), 401

        if user["banned"]:
            return jsonify({"ok": False, "error": "Tu cuenta ha sido baneada por la administración."}), 403

        if user["kicked_until"]:
            try:
                ku = user["kicked_until"]
                ku_dt = ku if isinstance(ku, datetime) else datetime.fromisoformat(str(ku))
                if ku_dt.tzinfo is not None:
                    ku_dt = ku_dt.astimezone(timezone.utc).replace(tzinfo=None)
                if _utc_now() < ku_dt:
                    return jsonify({"ok": False, "error": "Has sido expulsado temporalmente de la sesión."}), 403
            except Exception:
                pass

        conn.execute(
            "UPDATE users SET kicked_until = NULL, last_seen = ? WHERE id = ?",
            (_utc_iso(), user["id"]),
        )
        conn.commit()

        session.clear()
        session.permanent = True
        session["user_id"] = int(user["id"])
        session.modified = True
        return _no_cache_json({"ok": True, "user_id": int(user["id"])})
    finally:
        conn.close()


@app.route("/api/logout", methods=["POST"])
def logout():
    uid = session.get("user_id")
    if uid:
        conn = get_db()
        try:
            past = (_utc_now() - timedelta(minutes=10)).isoformat()
            conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (past, uid))
            conn.commit()
        finally:
            conn.close()
    session.clear()
    return _no_cache_json({"ok": True})


@app.route("/api/state", methods=["GET"])
def get_state():
    uid = session.get("user_id")
    if not uid:
        return _no_cache_json({"logged_in": False})

    conn = get_db()
    try:
        me_row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not me_row:
            session.clear()
            return _no_cache_json({"logged_in": False})

        if me_row["banned"]:
            session.clear()
            return _no_cache_json({"logged_in": False, "force_reason": "Tu cuenta fue baneada por el administrador."})

        if me_row["kicked_until"]:
            try:
                ku = me_row["kicked_until"]
                ku_dt = ku if isinstance(ku, datetime) else datetime.fromisoformat(str(ku))
                if ku_dt.tzinfo is not None:
                    ku_dt = ku_dt.astimezone(timezone.utc).replace(tzinfo=None)
                if _utc_now() < ku_dt:
                    session.clear()
                    return _no_cache_json({"logged_in": False, "force_reason": "Fuiste expulsado de la sesión por el administrador."})
            except Exception:
                pass

        now_iso = _utc_iso()
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (now_iso, uid))
        purge_expired_stories(conn)
        conn.commit()

        rank_map, leaderboard = compute_user_rankings(conn)
        me = dict(me_row)
        me.pop("password", None)
        me_rk = rank_map.get(uid, {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0, "posts_count": 0, "reactions_count": 0})
        me.update(me_rk)
        is_admin = (me["role"] == "Administrador")

        cutoff = (_utc_now() - timedelta(seconds=45)).isoformat()
        online_rows = conn.execute(
            '''SELECT id, full_name, username, role, avatar, province, municipality
               FROM users WHERE banned = 0 AND last_seen >= ?''',
            (cutoff,),
        ).fetchall()
        online_users = []
        for r in online_rows:
            ou = dict(r)
            ou.update(rank_map.get(ou["id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0}))
            online_users.append(ou)

        all_rows = conn.execute(
            '''SELECT id, full_name, username, email, role, banned, province, municipality, cover, avatar, joined_at, last_seen
               FROM users WHERE id != ?''',
            (uid,),
        ).fetchall()
        other_users = []
        for r in all_rows:
            u = dict(r)
            if not is_admin and u["banned"]:
                continue
            u["is_online"] = (str(u["last_seen"] or "")) >= cutoff
            fr = conn.execute(
                '''SELECT * FROM friendships
                   WHERE (sender_id = ? AND receiver_id = ?)
                      OR (sender_id = ? AND receiver_id = ?)''',
                (uid, u["id"], u["id"], uid),
            ).fetchone()
            if not fr:
                u["friend_status"] = "none"
            elif fr["status"] == "accepted":
                u["friend_status"] = "friends"
            elif fr["sender_id"] == uid:
                u["friend_status"] = "sent"
            else:
                u["friend_status"] = "incoming"
                u["request_id"] = fr["id"]
            u.update(rank_map.get(u["id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0, "posts_count": 0, "reactions_count": 0}))
            other_users.append(u)

        stories_rows = conn.execute(
            '''SELECT s.*, u.full_name, u.username, u.role, u.avatar
               FROM stories s JOIN users u ON s.user_id = u.id
               WHERE u.banned = 0
               ORDER BY s.created_at DESC'''
        ).fetchall()

        viewers_rows = conn.execute(
            '''SELECT sv.story_id, sv.user_id, sv.viewed_at,
                      u.full_name, u.username, u.avatar, u.role
               FROM story_views sv
               JOIN users u ON sv.user_id = u.id
               JOIN stories s ON sv.story_id = s.id
               WHERE u.banned = 0 AND sv.user_id != s.user_id
               ORDER BY sv.viewed_at DESC'''
        ).fetchall()
        viewers_by_story = {}
        for vr in viewers_rows:
            viewers_by_story.setdefault(vr["story_id"], []).append(dict(vr))

        s_rx_map = {}
        for sr in conn.execute("SELECT story_id, reaction, COUNT(*) as cnt FROM story_reactions GROUP BY story_id, reaction").fetchall():
            s_rx_map.setdefault(sr["story_id"], {})[sr["reaction"]] = sr["cnt"]
        my_s_rx_map = {
            r["story_id"]: r["reaction"]
            for r in conn.execute("SELECT story_id, reaction FROM story_reactions WHERE user_id = ?", (uid,)).fetchall()
        }

        stories = []
        for r in stories_rows:
            sd = dict(r)
            sd["image_fit"] = sd.get("image_fit") or "fit"
            v_list = viewers_by_story.get(sd["id"], [])
            sd["viewers"] = v_list
            sd["views_count"] = len(v_list)
            sd["reactions"] = s_rx_map.get(sd["id"], {})
            sd["my_reaction"] = my_s_rx_map.get(sd["id"], "")
            sd.update(rank_map.get(sd["user_id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0}))
            stories.append(sd)

        posts_rows = conn.execute(
            '''SELECT p.*, u.full_name, u.username, u.role, u.avatar, u.province, u.municipality, u.last_seen
               FROM posts p JOIN users u ON p.user_id = u.id
               WHERE u.banned = 0
               ORDER BY p.created_at DESC'''
        ).fetchall()

        p_viewers_rows = conn.execute(
            '''SELECT pv.post_id, pv.user_id, pv.viewed_at,
                      u.full_name, u.username, u.avatar, u.role
               FROM post_views pv
               JOIN users u ON pv.user_id = u.id
               WHERE u.banned = 0
               ORDER BY pv.viewed_at DESC'''
        ).fetchall()
        viewers_by_post = {}
        for pvr in p_viewers_rows:
            viewers_by_post.setdefault(pvr["post_id"], []).append(dict(pvr))

        all_comments = conn.execute(
            '''SELECT c.*, u.full_name, u.username, u.role, u.avatar,
                      p.content as post_content, pu.username as post_author
               FROM comments c
               JOIN users u ON c.user_id = u.id
               JOIN posts p ON c.post_id = p.id
               JOIN users pu ON p.user_id = pu.id
               ORDER BY c.created_at ASC'''
        ).fetchall()
        comments_by_post = {}
        replies_by_user = {}
        for cm in all_comments:
            d = dict(cm)
            d.update(rank_map.get(d["user_id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0}))
            comments_by_post.setdefault(d["post_id"], []).append(d)
            replies_by_user.setdefault(d["user_id"], []).append(d)

        all_reactions = conn.execute("SELECT post_id, reaction, COUNT(*) as cnt FROM post_reactions GROUP BY post_id, reaction").fetchall()
        reactions_by_post = {}
        for rx in all_reactions:
            reactions_by_post.setdefault(rx["post_id"], {})[rx["reaction"]] = rx["cnt"]

        my_reactions_rows = conn.execute("SELECT post_id, reaction FROM post_reactions WHERE user_id = ?", (uid,)).fetchall()
        my_reactions = {row["post_id"]: row["reaction"] for row in my_reactions_rows}

        saved_rows = conn.execute("SELECT post_id FROM saved_posts WHERE user_id = ?", (uid,)).fetchall()
        saved_ids = {row["post_id"] for row in saved_rows}

        received_reactions_rows = conn.execute(
            '''SELECT pr.id, pr.reaction, pr.post_id, u.username as actor_username, p.content as post_preview
               FROM post_reactions pr
               JOIN posts p ON pr.post_id = p.id
               JOIN users u ON pr.user_id = u.id
               WHERE p.user_id = ? AND pr.user_id != ?
               ORDER BY pr.id DESC LIMIT 20''',
            (uid, uid),
        ).fetchall()
        received_reactions = [dict(rr) for rr in received_reactions_rows]

        mention_rows = conn.execute(
            '''SELECT n.id, n.kind, n.post_id, n.body, n.is_read, n.created_at,
                      u.username as actor_username, u.full_name as actor_name
               FROM notifications n
               JOIN users u ON n.actor_id = u.id
               WHERE n.user_id = ?
               ORDER BY n.id DESC LIMIT 30''',
            (uid,),
        ).fetchall()
        mention_notifs = [dict(mr) for mr in mention_rows]

        incoming_msgs_rows = conn.execute(
            '''SELECT m.id, m.sender_id, m.receiver_id, m.body, m.image_thumb, m.created_at,
                      u.username as sender_username, u.full_name as sender_name, u.avatar as sender_avatar, u.role as sender_role
               FROM messages m
               JOIN users u ON m.sender_id = u.id
               WHERE m.receiver_id = ?
               ORDER BY m.id DESC LIMIT 40''',
            (uid,),
        ).fetchall()
        incoming_messages = []
        for im in incoming_msgs_rows:
            imd = dict(im)
            imd.update(rank_map.get(imd["sender_id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0}))
            incoming_messages.append(imd)

        reports = []
        if is_admin:
            rep_rows = conn.execute(
                '''SELECT r.*, u.username as reporter_username, p.content as post_content, p.image_thumb as post_image,
                          pu.username as author_username, pu.id as author_id
                   FROM reports r
                   JOIN users u ON r.reporter_id = u.id
                   JOIN posts p ON r.post_id = p.id
                   JOIN users pu ON p.user_id = pu.id
                   ORDER BY r.created_at DESC'''
            ).fetchall()
            reports = [dict(rep) for rep in rep_rows]

        posts = []
        for r in posts_rows:
            p = dict(r)
            p["image_fit"] = p.get("image_fit") or "fit"
            p["is_online"] = (str(p["last_seen"] or "")) >= cutoff
            p_viewers = viewers_by_post.get(p["id"], [])
            p["viewers"] = p_viewers
            p["views_count"] = len(p_viewers)
            p["comments"] = comments_by_post.get(p["id"], [])
            p["reactions"] = reactions_by_post.get(p["id"], {})
            p["my_reaction"] = my_reactions.get(p["id"], "")
            p["is_saved"] = p["id"] in saved_ids
            p.update(rank_map.get(p["user_id"], {"rank_pos": 0, "rank_tier": "novato", "rank_name": "Nuevo", "points": 0}))
            posts.append(p)

        return _no_cache_json({
            "logged_in": True,
            "me": me,
            "db_backend": _ACTIVE_BACKEND,
            "online_users": online_users,
            "other_users": other_users,
            "leaderboard": [
                {
                    **item,
                    **(
                        {"full_name": me["full_name"], "username": me["username"], "avatar": me.get("avatar", ""), "province": me.get("province", "")}
                        if item["user_id"] == uid else
                        next(({"full_name": ou["full_name"], "username": ou["username"], "avatar": ou.get("avatar", ""), "province": ou.get("province", "")} for ou in other_users if ou["id"] == item["user_id"]), {"full_name": "Usuario", "username": "usuario", "avatar": "", "province": ""})
                    )
                }
                for item in leaderboard[:25]
            ],
            "stories": stories,
            "posts": posts,
            "replies_by_user": replies_by_user,
            "received_reactions": received_reactions,
            "incoming_messages": incoming_messages,
            "mention_notifs": mention_notifs,
            "reports": reports,
        })
    finally:
        conn.close()


def _upsert_view(conn, table: str, id_col: str, item_id: int, uid: int, now_iso: str):
    if conn.is_mysql:
        conn.execute(
            f'''INSERT INTO {table} ({id_col}, user_id, viewed_at)
                VALUES (?, ?, ?)
                ON DUPLICATE KEY UPDATE viewed_at = VALUES(viewed_at)''',
            (item_id, uid, now_iso),
        )
    else:
        conn.execute(
            f'''INSERT INTO {table} ({id_col}, user_id, viewed_at)
                VALUES (?, ?, ?)
                ON CONFLICT({id_col}, user_id) DO UPDATE SET viewed_at = excluded.viewed_at''',
            (item_id, uid, now_iso),
        )


@app.route("/api/posts/<int:post_id>/view", methods=["POST"])
def view_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        _upsert_view(conn, "post_views", "post_id", post_id, uid, _utc_iso())
        conn.commit()
        cnt = conn.execute("SELECT COUNT(*) as c FROM post_views WHERE post_id = ?", (post_id,)).fetchone()["c"]
        return jsonify({"ok": True, "views_count": cnt})
    finally:
        conn.close()


@app.route("/api/stories/<int:story_id>/view", methods=["POST"])
def view_story(story_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        purge_expired_stories(conn)
        st = conn.execute("SELECT id, user_id FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not st:
            return jsonify({"ok": False, "expired": True}), 404
        if st["user_id"] != uid:
            _upsert_view(conn, "story_views", "story_id", story_id, uid, _utc_iso())
            conn.commit()
        cnt = conn.execute(
            '''SELECT COUNT(*) as c FROM story_views
               WHERE story_id = ? AND user_id != ?''',
            (story_id, st["user_id"]),
        ).fetchone()["c"]
        return jsonify({"ok": True, "views_count": cnt})
    finally:
        conn.close()


@app.route("/api/stories/<int:story_id>/react", methods=["POST"])
def react_story(story_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    reaction = (request.json or {}).get("reaction", "love")
    conn = get_db()
    try:
        purge_expired_stories(conn)
        st = conn.execute("SELECT id FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not st:
            return jsonify({"ok": False, "expired": True}), 404
        existing = conn.execute(
            "SELECT id, reaction FROM story_reactions WHERE story_id = ? AND user_id = ?",
            (story_id, uid),
        ).fetchone()
        if existing and existing["reaction"] == reaction:
            conn.execute("DELETE FROM story_reactions WHERE id = ?", (existing["id"],))
        elif existing:
            conn.execute("UPDATE story_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO story_reactions (story_id, user_id, reaction) VALUES (?, ?, ?)",
                (story_id, uid, reaction),
            )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/stories", methods=["POST"])
def create_story():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    data = request.json or {}
    text_c = (data.get("text_content") or "").strip()
    img_d = data.get("image_data") or ""
    img_fit = data.get("image_fit") if data.get("image_fit") in ("fit", "cover") else "fit"
    if not text_c and not img_d:
        return jsonify({"ok": False, "error": "Escribe algo o elige una foto para tu estado."}), 400
    now = _utc_now()
    expires = now + timedelta(hours=24)
    conn = get_db()
    try:
        purge_expired_stories(conn)
        conn.execute(
            '''INSERT INTO stories (user_id, text_content, image_data, image_fit, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?)''',
            (uid, text_c, img_d, img_fit, now.isoformat(), expires.isoformat()),
        )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/stories/<int:story_id>", methods=["DELETE"])
def delete_story(story_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        conn.execute("DELETE FROM story_views WHERE story_id = ?", (story_id,))
        conn.execute("DELETE FROM story_reactions WHERE story_id = ?", (story_id,))
        conn.execute("DELETE FROM stories WHERE id = ? AND user_id = ?", (story_id, uid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/users/<int:target_id>/role", methods=["POST"])
def set_user_role(target_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False, "error": "No autenticado."}), 401
    conn = get_db()
    try:
        me = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if not me or me["role"] != "Administrador":
            return jsonify({"ok": False, "error": "Solo el Administrador puede asignar rangos."}), 403
        new_role = (request.json or {}).get("role", "Usuario")
        if new_role not in ["Colaborador", "Usuario"]:
            return jsonify({"ok": False, "error": "Rango no válido."}), 400
        conn.execute("UPDATE users SET role = ? WHERE id = ? AND role != 'Administrador'", (new_role, target_id))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/admin/user_action", methods=["POST"])
def admin_user_action():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        me = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if not me or me["role"] != "Administrador":
            return jsonify({"ok": False, "error": "Acceso denegado."}), 403
        data = request.json or {}
        target_id = data.get("target_id")
        action = data.get("action")
        target = conn.execute("SELECT id, role FROM users WHERE id = ?", (target_id,)).fetchone()
        if not target or target["role"] == "Administrador":
            return jsonify({"ok": False, "error": "No se puede aplicar esta acción al Administrador."}), 400

        if action == "kick":
            exp = (_utc_now() + timedelta(minutes=15)).isoformat()
            past = (_utc_now() - timedelta(minutes=10)).isoformat()
            conn.execute("UPDATE users SET kicked_until = ?, last_seen = ? WHERE id = ?", (exp, past, target_id))
        elif action == "ban":
            past = (_utc_now() - timedelta(minutes=10)).isoformat()
            conn.execute("UPDATE users SET banned = 1, last_seen = ? WHERE id = ?", (past, target_id))
        elif action == "unban":
            conn.execute("UPDATE users SET banned = 0, kicked_until = NULL WHERE id = ?", (target_id,))
        elif action == "delete":
            conn.execute("DELETE FROM comments WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM post_reactions WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM saved_posts WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM posts WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM messages WHERE sender_id = ? OR receiver_id = ?", (target_id, target_id))
            conn.execute("DELETE FROM users WHERE id = ?", (target_id,))

        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/admin/post/<int:post_id>", methods=["DELETE"])
def admin_delete_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        me = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if not me or me["role"] != "Administrador":
            return jsonify({"ok": False, "error": "Acceso denegado."}), 403
        conn.execute("DELETE FROM comments WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM post_reactions WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM post_views WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM saved_posts WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM reports WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/report", methods=["POST"])
def report_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    reason = ((request.json or {}).get("reason") or "Contenido inapropiado").strip()
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO reports (post_id, reporter_id, reason, status) VALUES (?, ?, ?, 'pendiente')",
            (post_id, uid, reason),
        )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/admin/reports/<int:report_id>/resolve", methods=["POST"])
def resolve_report(report_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        me = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if not me or me["role"] != "Administrador":
            return jsonify({"ok": False, "error": "Acceso denegado."}), 403
        conn.execute("UPDATE reports SET status = 'revisado' WHERE id = ?", (report_id,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/save", methods=["POST"])
def toggle_save_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM saved_posts WHERE user_id = ? AND post_id = ?", (uid, post_id)).fetchone()
        if row:
            conn.execute("DELETE FROM saved_posts WHERE id = ?", (row["id"],))
            saved = False
        else:
            conn.execute("INSERT INTO saved_posts (user_id, post_id) VALUES (?, ?)", (uid, post_id))
            saved = True
        conn.commit()
        return jsonify({"ok": True, "saved": saved})
    finally:
        conn.close()


@app.route("/api/profile/update", methods=["POST"])
def update_profile():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    data = request.json or {}
    conn = get_db()
    try:
        if data.get("username"):
            clean_user = data["username"].strip().lstrip("@").lower()
            conn.execute("UPDATE users SET username = ? WHERE id = ?", (clean_user, uid))
        if data.get("avatar"):
            conn.execute("UPDATE users SET avatar = ? WHERE id = ?", (data["avatar"], uid))
        if data.get("cover"):
            conn.execute("UPDATE users SET cover = ? WHERE id = ?", (data["cover"], uid))
        if data.get("age") is not None and str(data.get("age")).strip() != "":
            try:
                age_val = int(data["age"])
                if 16 <= age_val <= 99:
                    conn.execute("UPDATE users SET age = ? WHERE id = ?", (age_val, uid))
            except (TypeError, ValueError):
                pass
        if data.get("province"):
            conn.execute("UPDATE users SET province = ? WHERE id = ?", (str(data["province"]).strip(), uid))
        if data.get("municipality"):
            conn.execute("UPDATE users SET municipality = ? WHERE id = ?", (str(data["municipality"]).strip(), uid))
        conn.commit()
        return jsonify({"ok": True})
    except Exception as e:
        if conn.is_mysql:
            try:
                conn._conn.rollback()
            except Exception:
                pass
        if isinstance(e, sqlite3.IntegrityError) or "unique" in str(e).lower() or "duplicate" in str(e).lower():
            return jsonify({"ok": False, "error": "Ese @usuario ya existe."}), 400
        return jsonify({"ok": False, "error": "Error al actualizar perfil."}), 500
    finally:
        conn.close()


@app.route("/api/chat/<int:other_id>/delete", methods=["POST"])
def delete_conversation(other_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    if int(other_id) == int(uid):
        return jsonify({"ok": False, "error": "Conversación inválida."}), 400
    conn = get_db()
    try:
        msg_ids = [
            r["id"]
            for r in conn.execute(
                '''SELECT id FROM messages
                   WHERE (sender_id = ? AND receiver_id = ?)
                      OR (sender_id = ? AND receiver_id = ?)''',
                (uid, other_id, other_id, uid),
            ).fetchall()
        ]
        if msg_ids:
            placeholders = ",".join("?" for _ in msg_ids)
            conn.execute(f"DELETE FROM message_reactions WHERE message_id IN ({placeholders})", msg_ids)
        conn.execute(
            '''DELETE FROM messages
               WHERE (sender_id = ? AND receiver_id = ?)
                  OR (sender_id = ? AND receiver_id = ?)''',
            (uid, other_id, other_id, uid),
        )
        a, b = pair_key(uid, other_id)
        conn.execute("DELETE FROM chat_sessions WHERE user_a = ? AND user_b = ?", (a, b))
        conn.commit()
        return jsonify({"ok": True, "deleted_ids": msg_ids})
    finally:
        conn.close()


@app.route("/api/messages/<int:msg_id>", methods=["DELETE"])
def delete_single_message(msg_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id FROM messages WHERE id = ? AND (sender_id = ? OR receiver_id = ?)",
            (msg_id, uid, uid),
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "Mensaje no encontrado."}), 404
        conn.execute("DELETE FROM message_reactions WHERE message_id = ?", (msg_id,))
        conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts", methods=["POST"])
def create_post():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    data = request.json or {}
    content = (data.get("content") or "").strip()
    image_thumb = data.get("image_thumb") or ""
    image_fit = data.get("image_fit") if data.get("image_fit") in ("fit", "cover") else "fit"
    shared_from = (data.get("shared_from") or "").strip()
    if not content and not image_thumb and not shared_from:
        return jsonify({"ok": False, "error": "Escribe algo o adjunta una foto."}), 400
    conn = get_db()
    try:
        conn.execute(
            '''INSERT INTO posts (user_id, content, image_thumb, image_fit, shared_from, likes)
               VALUES (?, ?, ?, ?, ?, 0)''',
            (uid, content, image_thumb, image_fit, shared_from),
        )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/repost", methods=["POST"])
def repost_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        orig = conn.execute(
            '''SELECT p.*, u.username as author_username
               FROM posts p JOIN users u ON p.user_id = u.id
               WHERE p.id = ?''',
            (post_id,),
        ).fetchone()
        if not orig:
            return jsonify({"ok": False, "error": "Publicación no encontrada."}), 404
        tag = f"@{orig['author_username']}"
        conn.execute(
            '''INSERT INTO posts (user_id, content, image_thumb, image_fit, shared_from, likes)
               VALUES (?, ?, ?, ?, ?, 0)''',
            (uid, orig["content"] or "", orig["image_thumb"] or "", orig["image_fit"] or "fit", tag),
        )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/react", methods=["POST"])
def react_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    reaction = (request.json or {}).get("reaction", "like")
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id, reaction FROM post_reactions WHERE post_id = ? AND user_id = ?",
            (post_id, uid),
        ).fetchone()
        if existing and existing["reaction"] == reaction:
            conn.execute("DELETE FROM post_reactions WHERE id = ?", (existing["id"],))
        elif existing:
            conn.execute("UPDATE post_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO post_reactions (post_id, user_id, reaction) VALUES (?, ?, ?)",
                (post_id, uid, reaction),
            )
        total = conn.execute("SELECT COUNT(*) as c FROM post_reactions WHERE post_id = ?", (post_id,)).fetchone()["c"]
        conn.execute("UPDATE posts SET likes = ? WHERE id = ?", (total, post_id))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/comment", methods=["POST"])
def comment_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    data = request.json or {}
    body = (data.get("body") or "").strip()
    parent_id = data.get("parent_id")
    if not body:
        return jsonify({"ok": False, "error": "El comentario no puede estar vacío."}), 400
    conn = get_db()
    try:
        conn.execute(
            '''INSERT INTO comments (post_id, user_id, parent_id, body)
               VALUES (?, ?, ?, ?)''',
            (post_id, uid, parent_id, body),
        )
        mentioned = set(re.findall(r"@([a-zA-Z0-9_.]+)", body))
        for uname in mentioned:
            row = conn.execute("SELECT id FROM users WHERE LOWER(username) = ?", (uname.lower(),)).fetchone()
            if row and row["id"] != uid:
                conn.execute(
                    '''INSERT INTO notifications (user_id, actor_id, kind, post_id, body)
                       VALUES (?, ?, 'mention', ?, ?)''',
                    (row["id"], uid, post_id, body[:120]),
                )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/friends/request", methods=["POST"])
def send_friend_request():
    uid = session.get("user_id")
    target_id = (request.json or {}).get("target_id")
    if not uid or not target_id:
        return jsonify({"ok": False, "error": "Datos incompletos."}), 400
    if int(target_id) == int(uid):
        return jsonify({"ok": False, "error": "No puedes enviarte solicitud de amistad a ti mismo."}), 400
    conn = get_db()
    try:
        exists = conn.execute(
            '''SELECT id FROM friendships
               WHERE (sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?)''',
            (uid, target_id, target_id, uid),
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO friendships (sender_id, receiver_id, status) VALUES (?, ?, 'pending')",
                (uid, target_id),
            )
            conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/friends/accept", methods=["POST"])
def accept_friend_request():
    uid = session.get("user_id")
    req_id = (request.json or {}).get("request_id")
    conn = get_db()
    try:
        conn.execute("UPDATE friendships SET status = 'accepted' WHERE id = ? AND receiver_id = ?", (req_id, uid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/chat/<int:other_id>/open", methods=["POST"])
def open_chat_session(other_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    a, b = pair_key(uid, other_id)
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM chat_sessions WHERE user_a = ? AND user_b = ?", (a, b)).fetchone()
        if row:
            conn.execute("UPDATE chat_sessions SET closed_by_user_id = 0, closed_at = NULL WHERE id = ?", (row["id"],))
        else:
            conn.execute("INSERT INTO chat_sessions (user_a, user_b, closed_by_user_id) VALUES (?, ?, 0)", (a, b))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/notifications/mark_read", methods=["POST"])
def mark_notifications_read():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    kind = (request.json or {}).get("kind", "all")
    conn = get_db()
    try:
        if kind == "mentions":
            conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (uid,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/messages/<int:msg_id>/react", methods=["POST"])
def react_to_message(msg_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    reaction = (request.json or {}).get("reaction", "love")
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id, reaction FROM message_reactions WHERE message_id = ? AND user_id = ?",
            (msg_id, uid),
        ).fetchone()
        if existing:
            if existing["reaction"] == reaction:
                conn.execute("DELETE FROM message_reactions WHERE id = ?", (existing["id"],))
            else:
                conn.execute("UPDATE message_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO message_reactions (message_id, user_id, reaction) VALUES (?, ?, ?)",
                (msg_id, uid, reaction),
            )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/chat/<int:other_id>/close_both", methods=["POST"])
def close_chat_both(other_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    a, b = pair_key(uid, other_id)
    now_iso = _utc_iso()
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM chat_sessions WHERE user_a = ? AND user_b = ?", (a, b)).fetchone()
        if row:
            conn.execute(
                "UPDATE chat_sessions SET closed_by_user_id = ?, closed_at = ? WHERE id = ?",
                (uid, now_iso, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO chat_sessions (user_a, user_b, closed_by_user_id, closed_at) VALUES (?, ?, ?, ?)",
                (a, b, uid, now_iso),
            )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/chat/<int:other_id>", methods=["GET", "POST"])
def chat_messages(other_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    a, b = pair_key(uid, other_id)
    conn = get_db()
    try:
        sess_row = conn.execute("SELECT closed_by_user_id FROM chat_sessions WHERE user_a = ? AND user_b = ?", (a, b)).fetchone()
        closed_by = sess_row["closed_by_user_id"] if sess_row else 0

        if request.method == "POST":
            data = request.json or {}
            body = (data.get("body") or "").strip()
            image_thumb = data.get("image_thumb") or ""
            if body or image_thumb:
                if sess_row:
                    conn.execute("UPDATE chat_sessions SET closed_by_user_id = 0, closed_at = NULL WHERE id = ?", (sess_row["id"],))
                else:
                    conn.execute("INSERT INTO chat_sessions (user_a, user_b, closed_by_user_id) VALUES (?, ?, 0)", (a, b))
                conn.execute(
                    "INSERT INTO messages (sender_id, receiver_id, body, image_thumb) VALUES (?, ?, ?, ?)",
                    (uid, other_id, body, image_thumb),
                )
                conn.commit()
                closed_by = 0

        rows = conn.execute(
            '''SELECT * FROM messages
               WHERE (sender_id = ? AND receiver_id = ?)
                  OR (sender_id = ? AND receiver_id = ?)
               ORDER BY id ASC''',
            (uid, other_id, other_id, uid),
        ).fetchall()
        msgs = []
        for r in rows:
            m = dict(r)
            rx_rows = conn.execute(
                '''SELECT reaction, COUNT(*) as cnt FROM message_reactions
                   WHERE message_id = ? GROUP BY reaction''',
                (m["id"],),
            ).fetchall()
            m["reactions"] = {rx["reaction"]: rx["cnt"] for rx in rx_rows}
            my_rx = conn.execute(
                "SELECT reaction FROM message_reactions WHERE message_id = ? AND user_id = ?",
                (m["id"], uid),
            ).fetchone()
            m["my_reaction"] = my_rx["reaction"] if my_rx else ""
            msgs.append(m)

        return jsonify({
            "ok": True,
            "closed_by_other": bool(closed_by and closed_by != uid),
            "messages": msgs,
        })
    finally:
        conn.close()

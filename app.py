import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, session, render_template_string

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "busco_secret_key_luisernesto95_v9_lowram")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True

DEFAULT_BASE_DIR = "/storage/emulated/0/Download" if os.path.exists("/storage/emulated/0/Download") else "."
DB_NAME = os.environ.get("DB_PATH") or os.path.join(DEFAULT_BASE_DIR, "busco_v9.db")
os.makedirs(os.path.dirname(os.path.abspath(DB_NAME)), exist_ok=True)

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


# ================= BASE DE DATOS SQLITE (BAJO CONSUMO) =================
def get_db():
    conn = sqlite3.connect(DB_NAME, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return conn


def purge_expired_stories(conn=None):
    own_conn = False
    if conn is None:
        conn = get_db()
        own_conn = True
    try:
        now_iso = datetime.utcnow().isoformat()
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

    c.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        username TEXT UNIQUE NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        role TEXT DEFAULT 'Usuario',
        banned INTEGER DEFAULT 0,
        kicked_until TIMESTAMP,
        gender TEXT,
        age INTEGER,
        province TEXT,
        municipality TEXT,
        avatar TEXT DEFAULT '',
        cover TEXT DEFAULT '',
        joined_at TEXT,
        last_seen TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        content TEXT NOT NULL,
        image_thumb TEXT DEFAULT '',
        image_fit TEXT DEFAULT 'fit',
        shared_from TEXT DEFAULT '',
        likes INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )''')

    try:
        c.execute("ALTER TABLE posts ADD COLUMN image_fit TEXT DEFAULT 'fit'")
    except Exception:
        pass

    c.execute('''CREATE TABLE IF NOT EXISTS post_views (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(post_id, user_id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS saved_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        post_id INTEGER NOT NULL,
        UNIQUE(user_id, post_id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS post_reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        reaction TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(post_id, user_id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        parent_id INTEGER,
        body TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(post_id) REFERENCES posts(id),
        FOREIGN KEY(user_id) REFERENCES users(id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        reporter_id INTEGER NOT NULL,
        reason TEXT NOT NULL,
        status TEXT DEFAULT 'pendiente',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS stories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        text_content TEXT,
        image_data TEXT,
        image_fit TEXT DEFAULT 'fit',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at TIMESTAMP NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )''')

    try:
        c.execute("ALTER TABLE stories ADD COLUMN image_fit TEXT DEFAULT 'fit'")
    except Exception:
        pass

    c.execute('''CREATE TABLE IF NOT EXISTS story_views (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        story_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(story_id, user_id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS story_reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        story_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        reaction TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(story_id, user_id)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS friendships (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        status TEXT DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS chat_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_a INTEGER NOT NULL,
        user_b INTEGER NOT NULL,
        closed_by_user_id INTEGER DEFAULT 0,
        closed_at TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        body TEXT DEFAULT '',
        image_thumb TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        actor_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        post_id INTEGER,
        message_id INTEGER,
        body TEXT DEFAULT '',
        is_read INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS message_reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        reaction TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(message_id, user_id)
    )''')

    admin_email = "luisernestorb95@gmail.com"
    existing_admin = c.execute("SELECT id FROM users WHERE LOWER(email) = ?", (admin_email.lower(),)).fetchone()
    now_iso = datetime.utcnow().isoformat()

    if not existing_admin:
        c.execute('''INSERT INTO users
            (full_name, username, email, password, role, banned, gender, age, province, municipality, joined_at, last_seen)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)''',
            ("ঔ𝕷𝖚𝖎𝖘 𝕰𝖗𝖓𝖊𝖘𝖙𝖔ツ", "luisernesto95", admin_email, "Luisito1995*",
             "Administrador", "Masculino", 31, "La Habana", "Plaza de la Revolución", "28 nov. 2026", now_iso))
        admin_id = c.lastrowid
        c.execute('''INSERT INTO posts (user_id, content, image_fit, likes)
                     VALUES (?, ?, 'fit', ?)''',
                  (admin_id, "Bienvenido a Busco. Publica libremente, reacciona, guarda tus posts favoritos y usa el chat privado.", 1))
    else:
        c.execute('''UPDATE users
                     SET full_name = ?, password = ?, role = 'Administrador', banned = 0
                     WHERE id = ?''',
                  ("ঔ𝕷𝖚𝖎𝖘 𝕰𝖗𝖓𝖊𝖘𝖙𝖔ツ", "Luisito1995*", existing_admin["id"]))

    purge_expired_stories(conn)
    conn.commit()
    conn.close()


init_db()


def _story_cleaner_loop():
    while True:
        time.sleep(300)
        try:
            purge_expired_stories()
        except Exception:
            pass


threading.Thread(target=_story_cleaner_loop, daemon=True).start()


def pair_key(a, b):
    return (min(a, b), max(a, b))


# ================= RUTAS API =================
@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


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
        now = datetime.utcnow().isoformat()
        joined_str = datetime.now().strftime("%d %b. %Y")
        cur = conn.execute('''INSERT INTO users
            (full_name, username, email, password, role, banned, gender, age, province, municipality, joined_at, last_seen)
            VALUES (?, ?, ?, ?, 'Usuario', 0, ?, ?, ?, ?, ?, ?)''',
            (full_name, username, email, password, gender, age, province, municipality, joined_str, now))
        conn.commit()
        session.clear()
        session["user_id"] = cur.lastrowid
        session.permanent = True
        return jsonify({"ok": True})
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "El correo o @usuario ya está registrado."}), 400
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
        user = conn.execute('''SELECT * FROM users
                               WHERE (LOWER(email) = ? OR LOWER(username) = ?) AND password = ?''',
                            (clean_email, clean_user, password)).fetchone()

        if not user:
            return jsonify({"ok": False, "error": "Usuario/correo o contraseña incorrectos."}), 401

        if user["banned"]:
            return jsonify({"ok": False, "error": "Tu cuenta ha sido baneada por la administración."}), 403

        if user["kicked_until"]:
            try:
                if datetime.utcnow() < datetime.fromisoformat(user["kicked_until"]):
                    return jsonify({"ok": False, "error": "Has sido expulsado temporalmente de la sesión."}), 403
            except Exception:
                pass

        conn.execute("UPDATE users SET kicked_until = NULL, last_seen = ? WHERE id = ?",
                     (datetime.utcnow().isoformat(), user["id"]))
        conn.commit()

        session.clear()
        session["user_id"] = user["id"]
        session.permanent = True
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/logout", methods=["POST"])
def logout():
    uid = session.get("user_id")
    if uid:
        conn = get_db()
        try:
            past = (datetime.utcnow() - timedelta(minutes=10)).isoformat()
            conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (past, uid))
            conn.commit()
        finally:
            conn.close()
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/state", methods=["GET"])
def get_state():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"logged_in": False})

    conn = get_db()
    try:
        me_row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not me_row:
            session.clear()
            return jsonify({"logged_in": False})

        if me_row["banned"]:
            session.clear()
            return jsonify({"logged_in": False, "force_reason": "Tu cuenta fue baneada por el administrador."})

        if me_row["kicked_until"]:
            try:
                if datetime.utcnow() < datetime.fromisoformat(me_row["kicked_until"]):
                    session.clear()
                    return jsonify({"logged_in": False, "force_reason": "Fuiste expulsado de la sesión por el administrador."})
            except Exception:
                pass

        now_iso = datetime.utcnow().isoformat()
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (now_iso, uid))
        purge_expired_stories(conn)
        conn.commit()

        me = dict(me_row)
        me.pop("password", None)
        is_admin = (me["role"] == "Administrador")

        cutoff = (datetime.utcnow() - timedelta(seconds=45)).isoformat()
        online_rows = conn.execute('''SELECT id, full_name, username, role, avatar, province, municipality
                                      FROM users WHERE banned = 0 AND last_seen >= ?''', (cutoff,)).fetchall()
        online_users = [dict(r) for r in online_rows]

        all_rows = conn.execute('''SELECT id, full_name, username, email, role, banned, province, municipality, cover, avatar, joined_at, last_seen
                                   FROM users WHERE id != ?''', (uid,)).fetchall()
        other_users = []
        for r in all_rows:
            u = dict(r)
            if not is_admin and u["banned"]:
                continue
            u["is_online"] = (u["last_seen"] or "") >= cutoff
            fr = conn.execute('''SELECT * FROM friendships
                                 WHERE (sender_id = ? AND receiver_id = ?)
                                    OR (sender_id = ? AND receiver_id = ?)''',
                              (uid, u["id"], u["id"], uid)).fetchone()
            if not fr:
                u["friend_status"] = "none"
            elif fr["status"] == "accepted":
                u["friend_status"] = "friends"
            elif fr["sender_id"] == uid:
                u["friend_status"] = "sent"
            else:
                u["friend_status"] = "incoming"
                u["request_id"] = fr["id"]
            other_users.append(u)

        stories_rows = conn.execute('''SELECT s.*, u.full_name, u.username, u.role, u.avatar
                                       FROM stories s JOIN users u ON s.user_id = u.id
                                       WHERE u.banned = 0
                                       ORDER BY s.created_at DESC''').fetchall()

        viewers_rows = conn.execute('''SELECT sv.story_id, sv.user_id, sv.viewed_at,
                                              u.full_name, u.username, u.avatar, u.role
                                       FROM story_views sv
                                       JOIN users u ON sv.user_id = u.id
                                       JOIN stories s ON sv.story_id = s.id
                                       WHERE u.banned = 0 AND sv.user_id != s.user_id
                                       ORDER BY sv.viewed_at DESC''').fetchall()
        viewers_by_story = {}
        for vr in viewers_rows:
            viewers_by_story.setdefault(vr["story_id"], []).append(dict(vr))

        s_rx_map = {}
        for sr in conn.execute("SELECT story_id, reaction, COUNT(*) as cnt FROM story_reactions GROUP BY story_id, reaction").fetchall():
            s_rx_map.setdefault(sr["story_id"], {})[sr["reaction"]] = sr["cnt"]
        my_s_rx_map = {r["story_id"]: r["reaction"] for r in conn.execute("SELECT story_id, reaction FROM story_reactions WHERE user_id = ?", (uid,)).fetchall()}

        stories = []
        for r in stories_rows:
            sd = dict(r)
            sd["image_fit"] = sd.get("image_fit") or "fit"
            v_list = viewers_by_story.get(sd["id"], [])
            sd["viewers"] = v_list
            sd["views_count"] = len(v_list)
            sd["reactions"] = s_rx_map.get(sd["id"], {})
            sd["my_reaction"] = my_s_rx_map.get(sd["id"], "")
            stories.append(sd)

        posts_rows = conn.execute('''SELECT p.*, u.full_name, u.username, u.role, u.avatar, u.province, u.municipality, u.last_seen
                                     FROM posts p JOIN users u ON p.user_id = u.id
                                     WHERE u.banned = 0
                                     ORDER BY p.created_at DESC''').fetchall()

        p_viewers_rows = conn.execute('''SELECT pv.post_id, pv.user_id, pv.viewed_at,
                                                 u.full_name, u.username, u.avatar, u.role
                                          FROM post_views pv
                                          JOIN users u ON pv.user_id = u.id
                                          WHERE u.banned = 0
                                          ORDER BY pv.viewed_at DESC''').fetchall()
        viewers_by_post = {}
        for pvr in p_viewers_rows:
            viewers_by_post.setdefault(pvr["post_id"], []).append(dict(pvr))

        all_comments = conn.execute('''SELECT c.*, u.full_name, u.username, u.role, u.avatar,
                                              p.content as post_content, pu.username as post_author
                                       FROM comments c
                                       JOIN users u ON c.user_id = u.id
                                       JOIN posts p ON c.post_id = p.id
                                       JOIN users pu ON p.user_id = pu.id
                                       ORDER BY c.created_at ASC''').fetchall()
        comments_by_post = {}
        replies_by_user = {}
        for cm in all_comments:
            d = dict(cm)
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

        received_reactions_rows = conn.execute('''
            SELECT pr.id, pr.reaction, pr.post_id, u.username as actor_username, p.content as post_preview
            FROM post_reactions pr
            JOIN posts p ON pr.post_id = p.id
            JOIN users u ON pr.user_id = u.id
            WHERE p.user_id = ? AND pr.user_id != ?
            ORDER BY pr.id DESC LIMIT 20
        ''', (uid, uid)).fetchall()
        received_reactions = [dict(rr) for rr in received_reactions_rows]

        mention_rows = conn.execute('''
            SELECT n.id, n.kind, n.post_id, n.body, n.is_read, n.created_at,
                   u.username as actor_username, u.full_name as actor_name
            FROM notifications n
            JOIN users u ON n.actor_id = u.id
            WHERE n.user_id = ?
            ORDER BY n.id DESC LIMIT 30
        ''', (uid,)).fetchall()
        mention_notifs = [dict(mr) for mr in mention_rows]

        incoming_msgs_rows = conn.execute('''
            SELECT m.id, m.sender_id, m.receiver_id, m.body, m.image_thumb, m.created_at,
                   u.username as sender_username, u.full_name as sender_name, u.avatar as sender_avatar
            FROM messages m
            JOIN users u ON m.sender_id = u.id
            WHERE m.receiver_id = ?
            ORDER BY m.id DESC LIMIT 40
        ''', (uid,)).fetchall()
        incoming_messages = [dict(im) for im in incoming_msgs_rows]

        reports = []
        if is_admin:
            rep_rows = conn.execute('''
                SELECT r.*, u.username as reporter_username, p.content as post_content, p.image_thumb as post_image,
                       pu.username as author_username, pu.id as author_id
                FROM reports r
                JOIN users u ON r.reporter_id = u.id
                JOIN posts p ON r.post_id = p.id
                JOIN users pu ON p.user_id = pu.id
                ORDER BY r.created_at DESC
            ''').fetchall()
            reports = [dict(rep) for rep in rep_rows]

        posts = []
        for r in posts_rows:
            p = dict(r)
            p["image_fit"] = p.get("image_fit") or "fit"
            p["is_online"] = (p["last_seen"] or "") >= cutoff
            p_viewers = viewers_by_post.get(p["id"], [])
            p["viewers"] = p_viewers
            p["views_count"] = len(p_viewers)
            p["comments"] = comments_by_post.get(p["id"], [])
            p["reactions"] = reactions_by_post.get(p["id"], {})
            p["my_reaction"] = my_reactions.get(p["id"], "")
            p["is_saved"] = p["id"] in saved_ids
            posts.append(p)

        return jsonify({
            "logged_in": True,
            "me": me,
            "online_users": online_users,
            "other_users": other_users,
            "stories": stories,
            "posts": posts,
            "replies_by_user": replies_by_user,
            "received_reactions": received_reactions,
            "incoming_messages": incoming_messages,
            "mention_notifs": mention_notifs,
            "reports": reports
        })
    finally:
        conn.close()


@app.route("/api/posts/<int:post_id>/view", methods=["POST"])
def view_post(post_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"ok": False}), 401
    conn = get_db()
    try:
        conn.execute('''INSERT INTO post_views (post_id, user_id, viewed_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(post_id, user_id) DO UPDATE SET viewed_at = excluded.viewed_at''',
                     (post_id, uid, datetime.utcnow().isoformat()))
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
            conn.execute('''INSERT INTO story_views (story_id, user_id, viewed_at)
                            VALUES (?, ?, ?)
                            ON CONFLICT(story_id, user_id) DO UPDATE SET viewed_at = excluded.viewed_at''',
                         (story_id, uid, datetime.utcnow().isoformat()))
            conn.commit()
        cnt = conn.execute('''SELECT COUNT(*) as c FROM story_views
                            WHERE story_id = ? AND user_id != ?''', (story_id, st["user_id"])).fetchone()["c"]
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
        existing = conn.execute("SELECT id, reaction FROM story_reactions WHERE story_id = ? AND user_id = ?",
                                (story_id, uid)).fetchone()
        if existing and existing["reaction"] == reaction:
            conn.execute("DELETE FROM story_reactions WHERE id = ?", (existing["id"],))
        elif existing:
            conn.execute("UPDATE story_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute("INSERT INTO story_reactions (story_id, user_id, reaction) VALUES (?, ?, ?)",
                         (story_id, uid, reaction))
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
    now = datetime.utcnow()
    expires = now + timedelta(hours=24)
    conn = get_db()
    try:
        purge_expired_stories(conn)
        conn.execute('''INSERT INTO stories (user_id, text_content, image_data, image_fit, created_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)''',
                     (uid, text_c, img_d, img_fit, now.isoformat(), expires.isoformat()))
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
            exp = (datetime.utcnow() + timedelta(minutes=15)).isoformat()
            past = (datetime.utcnow() - timedelta(minutes=10)).isoformat()
            conn.execute("UPDATE users SET kicked_until = ?, last_seen = ? WHERE id = ?", (exp, past, target_id))
        elif action == "ban":
            past = (datetime.utcnow() - timedelta(minutes=10)).isoformat()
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
        conn.execute("INSERT INTO reports (post_id, reporter_id, reason, status) VALUES (?, ?, ?, 'pendiente')",
                     (post_id, uid, reason))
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
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "Ese @usuario ya existe."}), 400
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
        msg_ids = [r["id"] for r in conn.execute('''SELECT id FROM messages
                                                     WHERE (sender_id = ? AND receiver_id = ?)
                                                        OR (sender_id = ? AND receiver_id = ?)''',
                                                  (uid, other_id, other_id, uid)).fetchall()]
        if msg_ids:
            placeholders = ",".join("?" for _ in msg_ids)
            conn.execute(f"DELETE FROM message_reactions WHERE message_id IN ({placeholders})", msg_ids)
        conn.execute('''DELETE FROM messages
                        WHERE (sender_id = ? AND receiver_id = ?)
                           OR (sender_id = ? AND receiver_id = ?)''',
                     (uid, other_id, other_id, uid))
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
        row = conn.execute("SELECT id FROM messages WHERE id = ? AND (sender_id = ? OR receiver_id = ?)",
                           (msg_id, uid, uid)).fetchone()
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
        conn.execute('''INSERT INTO posts (user_id, content, image_thumb, image_fit, shared_from, likes)
                        VALUES (?, ?, ?, ?, ?, 0)''', (uid, content, image_thumb, image_fit, shared_from))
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
        orig = conn.execute('''SELECT p.*, u.username as author_username
                               FROM posts p JOIN users u ON p.user_id = u.id
                               WHERE p.id = ?''', (post_id,)).fetchone()
        if not orig:
            return jsonify({"ok": False, "error": "Publicación no encontrada."}), 404
        tag = f"@{orig['author_username']}"
        conn.execute('''INSERT INTO posts (user_id, content, image_thumb, image_fit, shared_from, likes)
                        VALUES (?, ?, ?, ?, ?, 0)''',
                     (uid, orig["content"] or "", orig["image_thumb"] or "", orig["image_fit"] or "fit", tag))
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
        existing = conn.execute("SELECT id, reaction FROM post_reactions WHERE post_id = ? AND user_id = ?",
                                (post_id, uid)).fetchone()
        if existing and existing["reaction"] == reaction:
            conn.execute("DELETE FROM post_reactions WHERE id = ?", (existing["id"],))
        elif existing:
            conn.execute("UPDATE post_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute("INSERT INTO post_reactions (post_id, user_id, reaction) VALUES (?, ?, ?)",
                         (post_id, uid, reaction))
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
        conn.execute('''INSERT INTO comments (post_id, user_id, parent_id, body)
                        VALUES (?, ?, ?, ?)''', (post_id, uid, parent_id, body))
        mentioned = set(re.findall(r"@([a-zA-Z0-9_.]+)", body))
        for uname in mentioned:
            row = conn.execute("SELECT id FROM users WHERE LOWER(username) = ?", (uname.lower(),)).fetchone()
            if row and row["id"] != uid:
                conn.execute('''INSERT INTO notifications (user_id, actor_id, kind, post_id, body)
                                VALUES (?, ?, 'mention', ?, ?)''', (row["id"], uid, post_id, body[:120]))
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
        exists = conn.execute('''SELECT id FROM friendships
                                 WHERE (sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?)''',
                              (uid, target_id, target_id, uid)).fetchone()
        if not exists:
            conn.execute("INSERT INTO friendships (sender_id, receiver_id, status) VALUES (?, ?, 'pending')",
                         (uid, target_id))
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
        existing = conn.execute("SELECT id, reaction FROM message_reactions WHERE message_id = ? AND user_id = ?",
                                (msg_id, uid)).fetchone()
        if existing:
            if existing["reaction"] == reaction:
                conn.execute("DELETE FROM message_reactions WHERE id = ?", (existing["id"],))
            else:
                conn.execute("UPDATE message_reactions SET reaction = ? WHERE id = ?", (reaction, existing["id"]))
        else:
            conn.execute("INSERT INTO message_reactions (message_id, user_id, reaction) VALUES (?, ?, ?)",
                         (msg_id, uid, reaction))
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
    now_iso = datetime.utcnow().isoformat()
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM chat_sessions WHERE user_a = ? AND user_b = ?", (a, b)).fetchone()
        if row:
            conn.execute("UPDATE chat_sessions SET closed_by_user_id = ?, closed_at = ? WHERE id = ?",
                         (uid, now_iso, row["id"]))
        else:
            conn.execute("INSERT INTO chat_sessions (user_a, user_b, closed_by_user_id, closed_at) VALUES (?, ?, ?, ?)",
                         (a, b, uid, now_iso))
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
                conn.execute("INSERT INTO messages (sender_id, receiver_id, body, image_thumb) VALUES (?, ?, ?, ?)",
                             (uid, other_id, body, image_thumb))
                conn.commit()
                closed_by = 0

        rows = conn.execute('''SELECT * FROM messages
                               WHERE (sender_id = ? AND receiver_id = ?)
                                  OR (sender_id = ? AND receiver_id = ?)
                               ORDER BY id ASC''',
                            (uid, other_id, other_id, uid)).fetchall()
        msgs = []
        for r in rows:
            m = dict(r)
            rx_rows = conn.execute('''SELECT reaction, COUNT(*) as cnt FROM message_reactions
                                      WHERE message_id = ? GROUP BY reaction''', (m["id"],)).fetchall()
            m["reactions"] = {rx["reaction"]: rx["cnt"] for rx in rx_rows}
            my_rx = conn.execute("SELECT reaction FROM message_reactions WHERE message_id = ? AND user_id = ?",
                                 (m["id"], uid)).fetchone()
            m["my_reaction"] = my_rx["reaction"] if my_rx else ""
            msgs.append(m)

        return jsonify({
            "ok": True,
            "closed_by_other": bool(closed_by and closed_by != uid),
            "messages": msgs
        })
    finally:
        conn.close()


# ================= INTERFAZ MÓVIL FUTURISTA =================
HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>Busco 🔎</title>
    <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='14' cy='14' r='8.5' fill='none' stroke='%23ffd700' stroke-width='3.2'/%3E%3Ccircle cx='14' cy='14' r='5' fill='%2338bdf8' fill-opacity='0.28'/%3E%3Cpath d='M20.5 20.5L28 28' stroke='%23ff5e7e' stroke-width='3.6' stroke-linecap='round'/%3E%3C/svg%3E">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-black: #000000;
            --card-dark: #141417;
            --surface-soft: #1b1b1f;
            --gold: #d4af37;
            --gold-bright: #ffd700;
            --neon-green: #22c55e;
            --text-main: #ffffff;
            --text-muted: #9ca3af;
        }

        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Inter', sans-serif; -webkit-tap-highlight-color: transparent; }
        body { background: var(--bg-black); color: var(--text-main); overflow-x: hidden; min-height: 100vh; }
        body.light-theme { --bg-black: #f3f4f6; --card-dark: #ffffff; --surface-soft: #e5e7eb; --text-main: #111827; --text-muted: #4b5563; }

        .ico-svg { display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
        .ico-svg svg { width: 100%; height: 100%; display: block; }

        /* Reacciones animadas estilo Facebook */
        .fb-react-emoji {
            display: inline-flex; align-items: center; justify-content: center;
            width: 20px; height: 20px; transition: transform 0.22s cubic-bezier(0.34, 1.56, 0.64, 1);
        }
        .fb-react-emoji svg { width: 100%; height: 100%; }
        .fb-react-burst { animation: fbBurstPop 0.52s cubic-bezier(0.34, 1.56, 0.64, 1); }
        @keyframes fbBurstPop {
            0% { transform: scale(0.6) rotate(-10deg); }
            45% { transform: scale(1.48) rotate(8deg); }
            75% { transform: scale(0.92) rotate(-4deg); }
            100% { transform: scale(1) rotate(0deg); }
        }
        .fb-picker-popover {
            display: none; position: fixed; z-index: 720;
            background: #171820; border: 1px solid rgba(255, 215, 0, 0.35);
            border-radius: 999px; padding: 6px 10px; gap: 8px; align-items: center;
            box-shadow: 0 10px 26px rgba(0, 0, 0, 0.55);
            animation: pickerRise 0.18s ease-out;
        }
        .fb-picker-popover.open { display: inline-flex; }
        @keyframes pickerRise { from { opacity: 0; transform: translateY(8px) scale(0.9); } to { opacity: 1; transform: translateY(0) scale(1); } }
        .fb-picker-btn {
            background: none; border: none; cursor: pointer; padding: 3px;
            border-radius: 50%; display: inline-flex; align-items: center; justify-content: center;
            transition: transform 0.18s cubic-bezier(0.34, 1.56, 0.64, 1);
        }
        .fb-picker-btn:hover, .fb-picker-btn:active { transform: scale(1.35) translateY(-3px); }

        /* Sin sombras negras en Administrador */
        .badge-group { display: inline-flex; align-items: center; gap: 4px; vertical-align: middle; margin-left: 5px; }
        .role-pill {
            display: inline-flex; align-items: center; gap: 5px; padding: 4px 11px;
            border-radius: 999px; font-size: 0.72rem; font-weight: 800; margin-top: 5px;
            position: relative; overflow: hidden; box-shadow: none;
        }
        .role-admin {
            background: linear-gradient(120deg, rgba(14,165,233,0.28), rgba(250,204,21,0.24), rgba(56,189,248,0.28));
            background-size: 220% 220%;
            border: 1px solid #38bdf8; color: #e0f2fe;
            animation: roleShift 3.6s ease infinite;
        }
        .role-collab {
            background: linear-gradient(120deg, rgba(234,179,8,0.28), rgba(251,191,36,0.22), rgba(234,179,8,0.28));
            background-size: 200% 200%;
            border: 1px solid #ffd700; color: #fef08a;
            animation: roleShift 4s linear infinite;
        }
        .role-user {
            background: rgba(255, 255, 255, 0.08); border: 1px solid rgba(255, 255, 255, 0.2); color: var(--text-muted);
        }
        @keyframes roleShift { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }

        .role-anim-label {
            font-size: 0.7rem; font-weight: 800; letter-spacing: 0.3px;
            background: linear-gradient(90deg, #ffd700, #ffffff, #38bdf8, #ffd700);
            background-size: 220% auto; -webkit-background-clip: text; -webkit-text-fill-color: transparent;
            animation: shineText 2.8s linear infinite; margin-right: 3px;
        }
        .role-collab-label {
            background: linear-gradient(90deg, #eab308, #fff, #fbbf24, #eab308);
            background-size: 200% auto; -webkit-background-clip: text; -webkit-text-fill-color: transparent;
        }
        .crown-real {
            display: inline-flex;
            animation: crownGleam 2.8s ease-in-out infinite;
        }
        @keyframes crownGleam { 0%, 100% { transform: translateY(0) scale(1); } 50% { transform: translateY(-1.5px) scale(1.08); } }

        .busco-brand-header { text-align: center; margin-bottom: 18px; z-index: 20; position: relative; }
        .busco-title {
            font-size: 2.5rem; font-weight: 800; letter-spacing: 1.5px;
            background: linear-gradient(90deg, #ffd700, #ffffff, #ff5e7e, #39ff14, #ffd700);
            background-size: 250% auto; -webkit-background-clip: text; -webkit-text-fill-color: transparent;
            animation: shineText 4s linear infinite, floatTitle 3s ease-in-out infinite; display: inline-block;
        }
        .busco-lens-icon { display: inline-flex; width: 36px; height: 36px; vertical-align: middle; margin-left: 6px; animation: detectiveScan 2.4s ease-in-out infinite; }
        @keyframes shineText { to { background-position: 250% center; } }
        @keyframes floatTitle { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-4px); } }
        @keyframes detectiveScan { 0%, 100% { transform: rotate(-10deg) scale(1); } 50% { transform: rotate(12deg) scale(1.12); } }

        #auth-screen {
            position: fixed; inset: 0; background: #050507; display: flex; flex-direction: column;
            align-items: center; justify-content: center; z-index: 1000; padding: 22px; overflow-y: auto;
            transition: opacity 0.3s ease, transform 0.3s ease;
        }
        #auth-screen.hidden { opacity: 0; pointer-events: none; transform: scale(1.03); }

        .halo-wrapper {
            position: relative; width: 96vw; max-width: 470px; min-height: 102vw; max-height: 700px;
            display: flex; align-items: center; justify-content: center; padding: 56px 38px;
        }
        .ring { position: absolute; inset: 0; border: 2.5px solid transparent; pointer-events: none; }
        .ring-1 { border-color: #ff0055; animation: spinOpenClose1 5.5s ease-in-out infinite; }
        .ring-2 { border-color: #39ff14; animation: spinOpenClose2 6.5s ease-in-out infinite; }
        .ring-3 { border-color: #ffd700; animation: spinOpenClose3 4.8s ease-in-out infinite; }

        @keyframes spinOpenClose1 {
            0%, 100% { transform: rotate(0deg) scale(0.98); border-radius: 38% 62% 63% 37% / 41% 44% 56% 59%; }
            50% { transform: rotate(180deg) scale(1.03); border-radius: 62% 38% 37% 63% / 59% 56% 44% 41%; }
        }
        @keyframes spinOpenClose2 {
            0%, 100% { transform: rotate(360deg) scale(1.02); border-radius: 61% 39% 52% 48% / 44% 59% 41% 56%; }
            50% { transform: rotate(180deg) scale(0.97); border-radius: 39% 61% 48% 52% / 56% 41% 59% 44%; }
        }
        @keyframes spinOpenClose3 {
            0%, 100% { transform: rotate(0deg) scale(0.99); border-radius: 47% 53% 36% 64% / 58% 39% 61% 42%; }
            50% { transform: rotate(-180deg) scale(1.03); border-radius: 53% 47% 64% 36% / 42% 61% 39% 58%; }
        }

        .auth-box { position: relative; z-index: 10; width: 72%; max-width: 295px; text-align: center; }
        .input-emoji-wrap { position: relative; display: flex; align-items: center; margin-bottom: 12px; }
        .input-emoji-left { position: absolute; left: 13px; width: 18px; height: 18px; pointer-events: none; z-index: 2; }
        .eye-toggle-btn { position: absolute; right: 11px; width: 24px; height: 24px; background: none; border: none; cursor: pointer; z-index: 3; display: inline-flex; align-items: center; justify-content: center; }

        .pill-input, .pill-select {
            width: 100%; padding: 11px 38px 11px 38px; border-radius: 999px;
            border: 1.5px solid rgba(255, 255, 255, 0.28); background: rgba(16, 16, 20, 0.92);
            color: #fff; font-size: 0.88rem; outline: none;
        }
        .pill-input::placeholder { color: rgba(255, 255, 255, 0.36); }
        .pill-select { padding-left: 36px; padding-right: 12px; color: rgba(255, 255, 255, 0.88); }
        .pill-input.no-left { padding-left: 14px; padding-right: 14px; background: var(--surface-soft); color: var(--text-main); border-color: rgba(212, 175, 55, 0.25); }
        .pill-select.no-left { padding-left: 14px; background: var(--surface-soft); color: var(--text-main); border-color: rgba(212, 175, 55, 0.25); }
        .pill-select option { background: #141417; color: #fff; }

        .btn-login-grad {
            width: 100%; padding: 12px; border: none; border-radius: 999px;
            background: linear-gradient(90deg, #ff5e7e 0%, #f7d070 100%);
            color: #111; font-weight: 800; font-size: 0.95rem; cursor: pointer; margin-top: 6px;
        }
        .auth-switch { margin-top: 12px; font-size: 0.8rem; color: #ffd700; cursor: pointer; text-decoration: underline; }

        .gold-btn {
            position: relative; overflow: hidden;
            background: linear-gradient(145deg, rgba(65, 52, 26, 0.72) 0%, rgba(18, 16, 12, 0.92) 100%);
            border: 1.5px solid #d4af37;
            color: #fff7d6; border-radius: 999px; padding: 7px 13px; font-weight: 600; font-size: 0.78rem;
            cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 5px;
        }
        .gold-btn:active { transform: scale(0.95); }
        .gold-btn:disabled { opacity: 0.6; cursor: not-allowed; }

        .online-dot {
            position: absolute; bottom: 1px; right: 1px; width: 12px; height: 12px;
            background: #22c55e; border: 2px solid #000; border-radius: 50%;
            animation: pulseGreen 1.4s infinite; z-index: 5;
        }
        @keyframes pulseGreen { 0%, 100% { transform: scale(0.92); opacity: 1; } 50% { transform: scale(1.15); opacity: 0.65; } }

        #app-container { width: 100%; max-width: 480px; margin: 0 auto; padding-bottom: 104px; display: none; }

        .top-bar {
            display: flex; align-items: center; justify-content: space-between; padding: 10px 14px;
            position: sticky; top: 0; background: var(--bg-black); z-index: 50;
            border-bottom: 1px solid rgba(255,255,255,0.08); gap: 6px;
        }
        .top-actions { display: flex; align-items: center; gap: 6px; }
        .circle-icon-btn {
            width: 34px; height: 34px; border-radius: 50%; background: var(--surface-soft);
            border: 1px solid rgba(212, 175, 55, 0.3); color: var(--text-main);
            display: inline-flex; align-items: center; justify-content: center; cursor: pointer; position: relative;
        }
        .notif-bubble {
            position: absolute; top: -4px; right: -4px; min-width: 17px; height: 17px;
            padding: 0 4px; border-radius: 999px; background: #ef4444; color: #fff;
            font-size: 0.64rem; font-weight: 800; display: none; align-items: center; justify-content: center;
            border: 1.5px solid var(--bg-black);
        }
        .notif-bubble.show { display: inline-flex; }

        .app-busco-title {
            font-weight: 800; font-size: 1.22rem; letter-spacing: 0.7px;
            background: linear-gradient(90deg, #ffd700, #ffffff, #38bdf8, #ff5e7e, #22c55e, #ffd700);
            background-size: 280% auto;
            -webkit-background-clip: text; -webkit-text-fill-color: transparent;
            animation: shineText 3.2s linear infinite, buscoPulseTitle 2.4s ease-in-out infinite;
            display: inline-block;
        }
        @keyframes buscoPulseTitle { 0%, 100% { transform: translateY(0) scale(1); } 50% { transform: translateY(-2px) scale(1.04); } }
        .app-search-lens {
            display: inline-flex; width: 19px; height: 19px; vertical-align: middle;
            animation: detectiveScan 2s ease-in-out infinite;
        }

        .post-options-wrap { position: relative; flex-shrink: 0; }
        .gear-btn {
            width: 32px; height: 32px; border-radius: 50%; background: var(--surface-soft);
            border: 1px solid rgba(255,255,255,0.14); color: #e5e7eb;
            display: inline-flex; align-items: center; justify-content: center; cursor: pointer;
            font-size: 1.05rem; line-height: 1; transition: transform 0.2s, background 0.2s;
        }
        .gear-btn:hover, .gear-btn.open { background: rgba(212,175,55,0.18); border-color: #d4af37; transform: rotate(45deg); }
        .post-options-menu {
            display: none; position: absolute; top: 36px; right: 0; z-index: 40;
            min-width: 185px; background: #121218; border: 1px solid rgba(212,175,55,0.35);
            border-radius: 14px; overflow: hidden;
            animation: menuFadeIn 0.18s ease;
        }
        .post-options-menu.show { display: block; }
        @keyframes menuFadeIn { from { opacity: 0; transform: translateY(-6px); } to { opacity: 1; transform: translateY(0); } }
        .post-opt-item {
            display: flex; align-items: center; gap: 10px; width: 100%; padding: 11px 14px;
            background: none; border: none; color: #f3f4f6; font-size: 0.84rem; cursor: pointer; text-align: left;
        }
        .post-opt-item:hover { background: rgba(255,255,255,0.07); }
        .post-opt-item.danger { color: #ff5e7e; }

        .action-bar {
            display: flex; align-items: center; justify-content: space-between;
            margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.07);
            padding-left: 2px; padding-right: 2px;
        }
        .action-btn {
            background: none; border: none; color: #e5e7eb; cursor: pointer;
            display: inline-flex; align-items: center; gap: 5px; padding: 6px 8px;
            border-radius: 999px; font-size: 0.78rem; transition: color 0.15s, transform 0.15s;
        }
        .action-btn:hover { color: #ffd700; }
        .action-btn.liked { color: #ff4d6d; }
        .action-btn .act-ico { width: 20px; height: 20px; display: inline-flex; }
        .action-btn .act-ico svg { width: 100%; height: 100%; }
        .action-count { font-size: 0.75rem; color: #9ca3af; min-width: 10px; }

        .media-preview-box {
            position: relative; width: 100%; height: 195px; border-radius: 12px;
            overflow: hidden; background: var(--surface-soft); margin-bottom: 10px;
            border: 1px solid rgba(212, 175, 55, 0.25); display: none;
        }
        .media-preview-box img { width: 100%; height: 100%; display: block; }
        .fit-contain { object-fit: contain !important; background: #090a0f; }
        .fit-cover { object-fit: cover !important; }

        .fit-toggle-row {
            display: flex; align-items: center; justify-content: space-between; gap: 8px;
            margin-bottom: 10px; font-size: 0.76rem; color: var(--text-muted);
        }

        .share-sheet-backdrop {
            display: none; position: fixed; inset: 0; background: rgba(0, 0, 0, 0.72);
            z-index: 700; align-items: flex-end; justify-content: center;
        }
        .share-sheet-backdrop.open { display: flex; }
        .share-sheet-box {
            width: 100%; max-width: 480px; background: #0b0b0d;
            border-top-left-radius: 22px; border-top-right-radius: 22px;
            border-top: 1px solid rgba(255, 255, 255, 0.12);
            padding: 10px 16px 22px; animation: sheetSlideUp 0.2s ease-out;
        }
        @keyframes sheetSlideUp { from { transform: translateY(100%); } to { transform: translateY(0); } }
        .share-sheet-handle { width: 40px; height: 4px; border-radius: 999px; background: rgba(255, 255, 255, 0.24); margin: 0 auto 14px; }
        .share-sheet-title { font-size: 1rem; font-weight: 700; color: #ffffff; margin-bottom: 14px; padding-left: 2px; }
        .share-sheet-card { background: #17171a; border-radius: 16px; border: 1px solid rgba(255, 255, 255, 0.08); overflow: hidden; margin-bottom: 12px; }
        .share-sheet-row {
            width: 100%; background: transparent; border: none; border-bottom: 1px solid rgba(255, 255, 255, 0.07);
            color: #f3f4f6; padding: 15px 16px; font-size: 0.92rem; font-weight: 500;
            display: flex; align-items: center; gap: 14px; cursor: pointer; text-align: left;
        }
        .share-sheet-row:last-child { border-bottom: none; }
        .share-sheet-row:active { background: rgba(255, 255, 255, 0.06); }
        .share-sheet-cancel {
            width: 100%; background: #17171a; border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 16px; color: #ffffff; padding: 15px 16px;
            font-size: 0.94rem; font-weight: 600; cursor: pointer; text-align: center;
        }

        .user-profile-modal .card-box { padding: 0; overflow: hidden; max-height: 90vh; overflow-y: auto; }
        .up-cover { width: 100%; height: 150px; object-fit: cover; display: block; background: linear-gradient(135deg, #1b2a1e, #0d1117, #132219); }
        .up-avatar-row { display: flex; align-items: flex-end; justify-content: space-between; padding: 0 14px; margin-top: -42px; gap: 10px; }
        .up-avatar {
            width: 84px; height: 84px; border-radius: 50%; border: 3px solid var(--bg-black);
            object-fit: cover; background: var(--surface-soft); display: flex;
            align-items: center; justify-content: center; font-size: 1.6rem; font-weight: 700; color: #ffd700;
            overflow: hidden; flex-shrink: 0;
        }
        .up-avatar img { width: 100%; height: 100%; object-fit: cover; }
        .up-actions { display: flex; gap: 8px; margin-bottom: 8px; }
        .up-btn {
            border-radius: 999px; padding: 7px 16px; font-size: 0.82rem; font-weight: 600;
            border: 1px solid rgba(255,255,255,0.25); background: transparent; color: #fff; cursor: pointer;
        }
        .up-btn.primary { background: #fff; color: #111; border-color: #fff; }
        .up-info { padding: 10px 14px 16px; }
        .up-name { font-size: 1.15rem; font-weight: 800; }
        .up-handle { color: #9ca3af; font-size: 0.86rem; margin-bottom: 6px; }
        .up-meta { color: #9ca3af; font-size: 0.8rem; display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 8px; }
        .up-tabs { display: flex; border-bottom: 1px solid rgba(255,255,255,0.1); margin-top: 8px; }
        .up-tab { flex: 1; text-align: center; padding: 10px 4px; font-size: 0.82rem; color: #9ca3af; cursor: pointer; border-bottom: 2px solid transparent; }
        .up-tab.active { color: #fff; border-bottom-color: #ffd700; font-weight: 700; }

        .msg-inbox {
            position: fixed; inset: 0; background: #000; z-index: 560;
            display: none; flex-direction: column; max-width: 480px; margin: 0 auto;
        }
        .msg-inbox.open { display: flex; }
        .msg-inbox-header { display: flex; align-items: center; justify-content: space-between; padding: 12px 14px; border-bottom: 1px solid rgba(255,255,255,0.08); }
        .msg-inbox-title { font-weight: 800; font-size: 1.15rem; }
        .msg-conv-row { display: flex; align-items: center; gap: 12px; padding: 12px 16px; cursor: pointer; border-bottom: 1px solid rgba(255,255,255,0.05); }
        .msg-conv-row:active { background: rgba(255,255,255,0.06); }
        .msg-conv-avatar {
            width: 48px; height: 48px; border-radius: 50%; background: var(--surface-soft);
            display: flex; align-items: center; justify-content: center; overflow: hidden;
            font-weight: 700; color: #ffd700; flex-shrink: 0; border: 1.5px solid rgba(212,175,55,0.35);
        }
        .msg-conv-avatar img { width: 100%; height: 100%; object-fit: cover; }
        .msg-conv-meta { flex: 1; min-width: 0; }
        .msg-conv-name { font-weight: 700; font-size: 0.92rem; display: flex; align-items: center; gap: 4px; }
        .msg-conv-preview { font-size: 0.8rem; color: #9ca3af; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 2px; }
        .msg-conv-time { font-size: 0.72rem; color: #6b7280; flex-shrink: 0; }
        .msg-search-bar {
            margin: 10px 14px 16px; padding: 10px 14px; border-radius: 999px;
            background: #1c1c1e; border: none; color: #fff; width: calc(100% - 28px);
            font-size: 0.88rem; outline: none;
        }

        .chat-msg-react-btn {
            background: rgba(255,255,255,0.08); border: none; color: #e5e7eb;
            cursor: pointer; margin-top: 4px; padding: 3px 7px; border-radius: 999px;
            display: inline-flex; align-items: center; gap: 4px; font-size: 0.72rem;
        }
        .chat-msg-react-btn:hover { background: rgba(255,215,0,0.2); }
        .chat-rx-float {
            display: inline-flex; align-items: center; gap: 3px; font-size: 0.76rem;
            background: rgba(0,0,0,0.35); border-radius: 999px; padding: 2px 7px; margin-top: 4px;
        }

        .auth-creator { margin-top: 18px; text-align: center; font-size: 0.86rem; font-weight: 700; position: relative; z-index: 20; }
        .auth-creator .creator-text {
            background: linear-gradient(90deg, #ffd700, #ffffff, #ff5e7e, #39ff14, #ffd700);
            background-size: 250% auto; -webkit-background-clip: text; -webkit-text-fill-color: transparent;
            animation: shineText 4s linear infinite;
        }

        #home-top-extras { display: none; }
        #home-top-extras.visible { display: block; }

        .stories-row { display: flex; gap: 13px; overflow-x: auto; padding: 12px 14px; scrollbar-width: none; border-bottom: 1px solid rgba(255,255,255,0.07); align-items: flex-start; }
        .stories-row::-webkit-scrollbar { display: none; }
        .story-circle-item { display: flex; flex-direction: column; align-items: center; width: 68px; position: relative; cursor: pointer; flex-shrink: 0; }
        .story-ring-wrap {
            position: relative; width: 62px; height: 62px; border-radius: 50%; padding: 2.5px;
            background: linear-gradient(135deg, #f59e0b, #ea580c, #ffd700);
            display: flex; align-items: center; justify-content: center;
        }
        .story-ring-wrap.mine-ring { background: rgba(255,255,255,0.14); padding: 0; }
        .story-ring-inner {
            width: 100%; height: 100%; border-radius: 50%; overflow: hidden;
            background: var(--card-dark); display: flex; align-items: center; justify-content: center;
            font-weight: 700; color: #ffd700; font-size: 0.78rem; text-align: center;
        }
        .story-ring-inner img { width: 100%; height: 100%; object-fit: cover; }
        .story-plus-badge {
            position: absolute; bottom: -1px; right: -1px; width: 22px; height: 22px;
            border-radius: 50%; background: #ffffff; color: #111827; border: 2px solid var(--bg-black);
            display: flex; align-items: center; justify-content: center; z-index: 12; cursor: pointer;
        }
        .story-sub-badge {
            position: absolute; bottom: -1px; right: -1px; width: 22px; height: 22px;
            border-radius: 50%; background: #e5e7eb; color: #111827; border: 2px solid var(--bg-black);
            display: flex; align-items: center; justify-content: center; z-index: 11;
        }
        .story-delete-btn {
            position: absolute; top: -3px; left: -1px; width: 20px; height: 20px;
            border-radius: 50%; background: #dc2626; color: #fff; border: 1.5px solid #000;
            display: flex; align-items: center; justify-content: center; z-index: 13; cursor: pointer;
        }
        .story-label { font-size: 0.72rem; color: var(--text-main); margin-top: 6px; max-width: 68px; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

        .story-viewer-box { width: 100%; max-width: 420px; max-height: 88vh; overflow-y: auto; }
        .story-stats-bar {
            display: flex; align-items: center; justify-content: space-between;
            padding: 9px 12px; border-radius: 12px; background: var(--surface-soft);
            margin-bottom: 10px; font-size: 0.8rem; color: var(--text-main);
        }
        .story-stat-item { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; }
        .story-viewers-box {
            margin-top: 12px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.09);
        }
        .story-viewer-row {
            display: flex; align-items: center; justify-content: space-between; gap: 10px;
            padding: 7px 8px; border-radius: 10px; background: var(--surface-soft); margin-bottom: 6px;
        }

        .online-strip { display: flex; gap: 12px; overflow-x: auto; padding: 9px 16px; border-bottom: 1px solid rgba(255,255,255,0.06); scrollbar-width: none; }
        .online-strip::-webkit-scrollbar { display: none; }
        .online-user-pill { display: flex; flex-direction: column; align-items: center; min-width: 56px; cursor: pointer; }
        .avatar-wrap { position: relative; width: 44px; height: 44px; }
        .avatar-img {
            width: 100%; height: 100%; border-radius: 50%; object-fit: cover;
            background: var(--surface-soft); border: 1.5px solid #d4af37;
            display: flex; align-items: center; justify-content: center; font-weight: 700; color: #ffd700;
        }

        .view-section { display: none; padding: 14px; }
        .view-section.active { display: block; }
        .card-box { background: var(--card-dark); border: 1px solid rgba(212, 175, 55, 0.25); border-radius: 18px; padding: 14px; margin-bottom: 14px; }

        .profile-banner-card { background: var(--card-dark); border: 1px solid rgba(212, 175, 55, 0.3); border-radius: 20px; padding: 12px; margin-bottom: 14px; }
        .banner-dim-label { font-size: 0.72rem; color: var(--text-muted); text-align: right; margin-bottom: 6px; }
        .cover-frame {
            position: relative; width: 100%; height: 145px; border-radius: 16px; overflow: hidden;
            background: linear-gradient(135deg, #1b2a1e, #0d1117, #132219); border: 1px solid rgba(255,255,255,0.1);
        }
        .cover-frame img { width: 100%; height: 100%; object-fit: cover; display: block; }
        .edit-cover-btn {
            position: absolute; top: 10px; right: 10px; background: rgba(17, 24, 39, 0.88);
            color: #fff; border: 1px solid rgba(255,255,255,0.25); border-radius: 10px;
            padding: 6px 11px; font-size: 0.76rem; font-weight: 600; cursor: pointer; z-index: 4;
        }
        .avatar-overlay-zone { position: relative; width: 92px; height: 92px; margin: -44px auto 8px; z-index: 6; }
        .edit-avatar-pencil {
            position: absolute; bottom: 0; right: 0; width: 28px; height: 28px; border-radius: 50%;
            background: #6366f1; color: #fff; border: 2px solid var(--card-dark);
            display: inline-flex; align-items: center; justify-content: center; cursor: pointer; z-index: 7; font-size: 0.85rem;
        }

        .info-row { display: flex; align-items: center; justify-content: space-between; padding: 11px 4px; border-bottom: 1px solid rgba(255,255,255,0.06); font-size: 0.85rem; }
        .info-row:last-child { border-bottom: none; }
        .seg-group { display: flex; background: var(--surface-soft); border-radius: 14px; padding: 4px; margin-top: 10px; gap: 4px; }
        .seg-btn { flex: 1; padding: 8px; border: none; border-radius: 10px; background: transparent; color: var(--text-muted); font-weight: 600; font-size: 0.82rem; cursor: pointer; }
        .seg-btn.active { background: rgba(255,255,255,0.14); color: var(--text-main); }

        .react-chip {
            background: var(--surface-soft); border: 1px solid rgba(255,255,255,0.12);
            color: var(--text-main); border-radius: 999px; padding: 5px 10px; font-size: 0.75rem;
            cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
            transition: transform 0.16s ease;
        }
        .react-chip:active { transform: scale(1.18); }

        .comments-panel { margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.07); }
        .comment-item { background: var(--surface-soft); border-radius: 12px; padding: 8px 11px; margin-bottom: 7px; font-size: 0.8rem; }
        .comment-reply { margin-left: 18px; border-left: 2px solid #d4af37; }

        .modal-overlay {
            display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.88);
            z-index: 650; align-items: center; justify-content: center; padding: 14px; overflow-y: auto;
        }
        .crop-stage {
            position: relative; width: 100%; height: 220px; border-radius: 14px;
            overflow: hidden; background: #09090b; border: 1.5px solid #d4af37;
            touch-action: none; display: flex; align-items: center; justify-content: center; margin-bottom: 10px;
        }
        .crop-stage img { max-width: none; transform-origin: center center; user-select: none; cursor: grab; }

        .drawer-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.72); z-index: 400; display: none; }
        .drawer-panel {
            position: fixed; top: 0; left: 0; bottom: 0; width: 80%; max-width: 320px;
            background: var(--card-dark); border-right: 1px solid rgba(212, 175, 55, 0.3);
            padding: 18px; z-index: 410; transform: translateX(-100%); transition: transform 0.25s ease;
            overflow-y: auto;
        }
        .drawer-panel.open { transform: translateX(0); }
        .drawer-link { display: flex; align-items: center; gap: 11px; padding: 10px 8px; color: var(--text-main); font-size: 0.88rem; cursor: pointer; border-radius: 10px; }
        .drawer-link:hover { background: var(--surface-soft); }

        .chat-modal {
            position: fixed; inset: 0; background: var(--bg-black); z-index: 550;
            display: none; flex-direction: column; width: 100%; max-width: 480px; margin: 0 auto;
        }
        .chat-messages { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
        .msg-bubble { max-width: 78%; padding: 10px 13px; border-radius: 16px; font-size: 0.86rem; }
        .msg-mine { align-self: flex-end; background: linear-gradient(135deg, #d4af37, #9c7a1c); color: #000; font-weight: 600; }
        .msg-theirs { align-self: flex-start; background: var(--surface-soft); color: var(--text-main); }
        .emoji-picker-strip { display: flex; gap: 8px; padding: 6px 12px; background: var(--card-dark); border-top: 1px solid rgba(255,255,255,0.08); overflow-x: auto; }

        .beating-heart { display: inline-flex; width: 17px; height: 17px; vertical-align: middle; margin-left: 3px; animation: heartbeat 1s infinite; }
        @keyframes heartbeat { 0%, 100% { transform: scale(1); } 25% { transform: scale(1.28); } 50% { transform: scale(1.05); } 75% { transform: scale(1.34); } }

        .bottom-nav {
            position: fixed; bottom: 10px; left: 50%; transform: translateX(-50%);
            width: 94%; max-width: 450px; background: var(--card-dark);
            border: 1px solid rgba(212, 175, 55, 0.3); border-radius: 999px;
            display: flex; justify-content: space-around; padding: 6px; z-index: 100;
        }
        .nav-tab { display: flex; flex-direction: column; align-items: center; padding: 6px 10px; border-radius: 999px; color: var(--text-muted); font-size: 0.68rem; cursor: pointer; gap: 2px; }
        .nav-tab.active { background: rgba(212, 175, 55, 0.2); color: #ffd700; font-weight: 700; }

        #techdev-fab-wrap {
            position: fixed; right: 16px; bottom: 78px; z-index: 520;
            display: none; align-items: center; gap: 4px; touch-action: none; user-select: none;
        }
        #techdev-fab-wrap.active-user { display: flex; }
        #techdev-fab-wrap.hidden-bot { display: none !important; }

        .techdev-robot-btn {
            position: relative; width: 46px; height: 46px; border-radius: 50%;
            background: radial-gradient(circle at 30% 25%, #243b55, #0b1320 75%);
            border: 1.8px solid #38bdf8;
            display: flex; align-items: center; justify-content: center; cursor: pointer;
            animation: botFloat 2.8s ease-in-out infinite;
            transition: transform 0.15s ease;
        }
        .techdev-robot-btn.dragging { animation: none; transform: scale(1.1); }
        @keyframes botFloat { 0%, 100% { transform: translateY(0px) rotate(-2deg); } 50% { transform: translateY(-4px) rotate(2deg); } }
        .robot-antenna-tip { animation: antennaPulse 1.6s ease-in-out infinite; transform-origin: center; }
        @keyframes antennaPulse { 0%, 100% { fill: #ffd700; opacity: 1; } 50% { fill: #39ff14; opacity: 0.65; } }
        .robot-eye-group { transform-box: fill-box; transform-origin: center; animation: robotBlink 4.2s infinite; }
        @keyframes robotBlink { 0%, 92%, 100% { transform: scaleY(1); } 96% { transform: scaleY(0.12); } }
        .robot-smile { animation: smileBob 2.6s ease-in-out infinite; transform-origin: center; }
        @keyframes smileBob { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.08); } }

        .techdev-hide-chip {
            width: 20px; height: 20px; border-radius: 50%;
            background: rgba(20, 20, 25, 0.92); border: 1px solid rgba(255,255,255,0.22);
            color: #e5e7eb; font-size: 0.66rem; font-weight: 800;
            display: inline-flex; align-items: center; justify-content: center; cursor: pointer;
        }

        #techdev-restore-chip {
            position: fixed; right: 14px; bottom: 82px; z-index: 515;
            display: none; align-items: center; gap: 6px;
            background: rgba(15, 23, 42, 0.92); border: 1.5px solid #38bdf8;
            color: #e0f2fe; border-radius: 999px; padding: 6px 12px;
            font-size: 0.75rem; font-weight: 700; cursor: pointer;
        }
        #techdev-restore-chip.show { display: inline-flex; }

        #techdev-chat-window {
            position: fixed; right: 14px; bottom: 134px; width: 92vw; max-width: 350px;
            max-height: 62vh; background: #101218; border: 1.5px solid #38bdf8;
            border-radius: 20px; z-index: 540; display: none; flex-direction: column; overflow: hidden;
        }
        #techdev-chat-window.open { display: flex; }
        .techdev-win-header {
            display: flex; align-items: center; justify-content: space-between;
            padding: 10px 14px; background: linear-gradient(90deg, rgba(14,165,233,0.22), rgba(212,175,55,0.16));
            border-bottom: 1px solid rgba(255,255,255,0.09);
        }
        .techdev-win-msgs { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 8px; min-height: 170px; max-height: 300px; }
        .td-msg { max-width: 84%; padding: 9px 12px; border-radius: 14px; font-size: 0.82rem; line-height: 1.4; word-break: break-word; }
        .td-msg-bot { align-self: flex-start; background: #1a1f2c; color: #f3f4f6; border: 1px solid rgba(56,189,248,0.25); }
        .td-msg-user { align-self: flex-end; background: linear-gradient(135deg, #ffd700, #d4af37); color: #000; font-weight: 600; }
        .techdev-win-input-bar { display: flex; gap: 6px; padding: 9px; background: #151821; border-top: 1px solid rgba(255,255,255,0.08); align-items: center; }
    </style>
</head>
<body>

    <svg width="0" height="0" style="position:absolute; visibility:hidden;">
        <defs>
            <linearGradient id="goldGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#fff6b3"/><stop offset="35%" stop-color="#f5c518"/><stop offset="70%" stop-color="#d49b10"/><stop offset="100%" stop-color="#8a5a00"/>
            </linearGradient>
            <linearGradient id="crownMetalVert" x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stop-color="#fff8c4"/><stop offset="28%" stop-color="#ffd700"/><stop offset="68%" stop-color="#c88a04"/><stop offset="100%" stop-color="#7c4f00"/>
            </linearGradient>
            <linearGradient id="velvetBase" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stop-color="#7f1d1d"/><stop offset="50%" stop-color="#dc2626"/><stop offset="100%" stop-color="#7f1d1d"/>
            </linearGradient>
            <radialGradient id="rubyGem" cx="35%" cy="30%" r="65%">
                <stop offset="0%" stop-color="#fecdd3"/><stop offset="45%" stop-color="#e11d48"/><stop offset="100%" stop-color="#6b0f24"/>
            </radialGradient>
            <radialGradient id="emeraldGem" cx="35%" cy="30%" r="65%">
                <stop offset="0%" stop-color="#bbf7d0"/><stop offset="45%" stop-color="#10b981"/><stop offset="100%" stop-color="#064e3b"/>
            </radialGradient>
            <radialGradient id="sapphireGem" cx="35%" cy="30%" r="65%">
                <stop offset="0%" stop-color="#bae6fd"/><stop offset="45%" stop-color="#0284c7"/><stop offset="100%" stop-color="#0c4a6e"/>
            </radialGradient>
            <linearGradient id="blueVerGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#0284c7"/>
            </linearGradient>
            <linearGradient id="heartGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#ff4d6d"/><stop offset="50%" stop-color="#ff0a54"/><stop offset="100%" stop-color="#ff9e00"/>
            </linearGradient>
        </defs>
    </svg>

    <!-- ================= PANTALLA LOGIN / REGISTRO ================= -->
    <div id="auth-screen">
        <div class="busco-brand-header">
            <span class="busco-title">Busco</span>
            <span class="busco-lens-icon ico-svg">
                <svg viewBox="0 0 36 36" fill="none">
                    <circle cx="15.5" cy="15.5" r="10" fill="rgba(56,189,248,0.18)" stroke="url(#goldGrad)" stroke-width="3.2"/>
                    <path d="M23.5 23.5L31.5 31.5" stroke="url(#goldGrad)" stroke-width="3.8" stroke-linecap="round"/>
                </svg>
            </span>
        </div>

        <div class="halo-wrapper">
            <div class="ring ring-1"></div>
            <div class="ring ring-2"></div>
            <div class="ring ring-3"></div>

            <div class="auth-box" id="login-form-box">
                <h2 style="margin-bottom:14px; font-size:1.25rem;">Iniciar Sesión</h2>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="8" r="4" fill="url(#goldGrad)"/><path d="M4.5 19.5C4.5 16.2 7.8 14 12 14C16.2 14 19.5 16.2 19.5 19.5" stroke="url(#goldGrad)" stroke-width="2.2" stroke-linecap="round"/></svg></span>
                    <input type="text" id="login-id" class="pill-input" placeholder="Usuario o correo" autocomplete="username">
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><circle cx="8.5" cy="12" r="4.5" stroke="url(#goldGrad)" stroke-width="2.2"/><path d="M13 12H21M18 12V15.5M21 12V14.5" stroke="url(#goldGrad)" stroke-width="2.2" stroke-linecap="round"/></svg></span>
                    <input type="password" id="login-pass" class="pill-input" placeholder="Contraseña" autocomplete="current-password">
                    <button type="button" class="eye-toggle-btn" onclick="togglePassword('login-pass', this)"></button>
                </div>
                <button class="btn-login-grad" onclick="doLogin()">Entrar</button>
                <div id="login-err" style="color:#ff5e7e; font-size:0.78rem; margin-top:6px;"></div>
                <div class="auth-switch" onclick="toggleAuth(true)">¿No tienes cuenta? Regístrate aquí</div>
                <div class="auth-creator">
                    <span class="creator-text">Creado por luisernesto95</span>
                    <span class="beating-heart ico-svg">
                        <svg viewBox="0 0 24 24" fill="none"><path d="M12 21.2C12 21.2 3 15.1 3 8.6C3 5.7 5.3 3.5 8.1 3.5C9.8 3.5 11.3 4.3 12 5.6C12.7 4.3 14.2 3.5 15.9 3.5C18.7 3.5 21 5.7 21 8.6C21 15.1 12 21.2 12 21.2Z" fill="url(#heartGrad)"/></svg>
                    </span>
                </div>
            </div>

            <div class="auth-box" id="register-form-box" style="display:none; max-height:74vh; overflow-y:auto; padding:4px;">
                <h2 style="margin-bottom:10px; font-size:1.15rem;">Crear Cuenta</h2>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><rect x="3" y="5" width="18" height="14" rx="3" stroke="url(#goldGrad)" stroke-width="2"/><circle cx="8.5" cy="12" r="2.2" fill="url(#goldGrad)"/><path d="M13 10H18M13 14H16.5" stroke="#e5e7eb" stroke-width="2" stroke-linecap="round"/></svg></span>
                    <input type="text" id="reg-name" class="pill-input" placeholder="Nombre y apellidos">
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="8.5" stroke="url(#goldGrad)" stroke-width="2"/><circle cx="12" cy="12" r="3.5" stroke="#38bdf8" stroke-width="2"/></svg></span>
                    <input type="text" id="reg-user" class="pill-input" placeholder="Nombre de usuario (@usuario)">
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><rect x="3" y="5" width="18" height="14" rx="3" stroke="url(#goldGrad)" stroke-width="2"/><path d="M4 7L12 13L20 7" stroke="#38bdf8" stroke-width="2" stroke-linecap="round"/></svg></span>
                    <input type="email" id="reg-email" class="pill-input" placeholder="Correo electrónico">
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><circle cx="8.5" cy="12" r="4.5" stroke="url(#goldGrad)" stroke-width="2.2"/><path d="M13 12H21M18 12V15.5M21 12V14.5" stroke="url(#goldGrad)" stroke-width="2.2" stroke-linecap="round"/></svg></span>
                    <input type="password" id="reg-pass" class="pill-input" placeholder="Contraseña">
                    <button type="button" class="eye-toggle-btn" onclick="togglePassword('reg-pass', this)"></button>
                </div>
                <div style="display:flex; gap:8px;">
                    <div class="input-emoji-wrap" style="flex:1; margin-bottom:10px;">
                        <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="8" stroke="url(#goldGrad)" stroke-width="2"/></svg></span>
                        <select id="reg-gender" class="pill-select">
                            <option value="">Sexo...</option>
                            <option value="Masculino">Masculino</option>
                            <option value="Femenino">Femenino</option>
                            <option value="Prefiero no decirlo">Prefiero no decirlo</option>
                        </select>
                    </div>
                    <div class="input-emoji-wrap" style="width:92px; margin-bottom:10px;">
                        <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><rect x="4" y="11" width="16" height="9" rx="2" fill="url(#goldGrad)"/></svg></span>
                        <input type="number" id="reg-age" class="pill-input" style="padding-left:30px; padding-right:8px;" placeholder="Edad" min="16" max="99">
                    </div>
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><path d="M12 21C12 21 19 14.8 19 9.5C19 5.6 15.9 2.5 12 2.5C8.1 2.5 5 5.6 5 9.5C5 14.8 12 21 12 21Z" stroke="url(#goldGrad)" stroke-width="2"/><circle cx="12" cy="9.5" r="2.5" fill="#22c55e"/></svg></span>
                    <select id="reg-province" class="pill-select" onchange="loadMunicipalities()">
                        <option value="">Selecciona tu Provincia...</option>
                    </select>
                </div>
                <div class="input-emoji-wrap">
                    <span class="input-emoji-left ico-svg"><svg viewBox="0 0 24 24" fill="none"><rect x="4" y="8" width="6" height="12" rx="1.5" fill="url(#goldGrad)"/><rect x="12" y="4" width="8" height="16" rx="1.5" stroke="#38bdf8" stroke-width="2"/></svg></span>
                    <select id="reg-municipality" class="pill-select">
                        <option value="">Primero elige provincia...</option>
                    </select>
                </div>
                <button class="btn-login-grad" onclick="doRegister()">Registrarme</button>
                <div id="reg-err" style="color:#ff5e7e; font-size:0.78rem; margin-top:6px;"></div>
                <div class="auth-switch" onclick="toggleAuth(false)">Ya tengo cuenta • Iniciar sesión</div>
            </div>
        </div>
    </div>

    <!-- ================= MENÚ LATERAL ================= -->
    <div id="drawer-backdrop" class="drawer-backdrop" onclick="goBackNav()"></div>
    <aside id="drawer-panel" class="drawer-panel">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:16px;">
            <span style="font-weight:800; font-size:1.25rem; color:#ffd700;">Busco 🔎</span>
            <button type="button" class="circle-icon-btn" onclick="goBackNav()">
                <span class="ico-svg" style="width:15px;height:15px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 6L18 18M18 6L6 18" stroke="#ff5e7e" stroke-width="2.5" stroke-linecap="round"/></svg></span>
            </button>
        </div>

        <div class="drawer-link" onclick="switchTabFromDrawer('feed')">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><path d="M3 10.5L12 3L21 10.5V20H15V14H9V20H3V10.5Z" stroke="url(#goldGrad)" stroke-width="2" stroke-linejoin="round"/></svg></span>
            <span>Inicio</span>
        </div>
        <div class="drawer-link" onclick="toggleDrawer(false); openSearchModal();">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="6.5" stroke="#38bdf8" stroke-width="2.2"/><path d="M16 16L21 21" stroke="url(#goldGrad)" stroke-width="2.4" stroke-linecap="round"/></svg></span>
            <span>Buscar (Usuarios / Posts)</span>
        </div>
        <div class="drawer-link" onclick="switchTabFromDrawer('saved')">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 4C6 3.4 6.4 3 7 3H17C17.6 3 18 3.4 18 4V21L12 17L6 21V4Z" fill="url(#goldGrad)"/></svg></span>
            <span>Guardados</span>
        </div>
        <div class="drawer-link" onclick="switchTabFromDrawer('users')">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="9" cy="8" r="3.2" stroke="#22c55e" stroke-width="2"/><path d="M3.5 19C3.5 16.2 6 14.2 9 14.2C12 14.2 14.5 16.2 14.5 19" stroke="#22c55e" stroke-width="2" stroke-linecap="round"/></svg></span>
            <span>Usuarios y Solicitudes</span>
        </div>
        <div class="drawer-link" onclick="switchTabFromDrawer('profile')">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="8" r="4" fill="url(#goldGrad)"/><path d="M4.5 19.5C4.5 16.2 7.8 14 12 14C16.2 14 19.5 16.2 19.5 19.5" stroke="url(#goldGrad)" stroke-width="2" stroke-linecap="round"/></svg></span>
            <span>Mi Perfil</span>
        </div>
        <div class="drawer-link" onclick="toggleDrawer(false); restoreTechDevBot();">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><rect x="4" y="6" width="16" height="13" rx="4" stroke="#38bdf8" stroke-width="2"/><circle cx="9" cy="12" r="1.5" fill="#ffd700"/><circle cx="15" cy="12" r="1.5" fill="#ffd700"/></svg></span>
            <span>Botón TechDev IA</span>
        </div>
        <div class="drawer-link" id="drawer-admin-link" style="display:none; color:#7dd3fc;" onclick="switchTabFromDrawer('admin')">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><path d="M12 2L4 6V12C4 17.2 7.4 21.8 12 23C16.6 21.8 20 17.2 20 12V6L12 2Z" fill="url(#blueVerGrad)"/></svg></span>
            <span>Panel Administrativo</span>
        </div>
        <div class="drawer-link" style="color:#ff5e7e; margin-top:12px;" onclick="doLogout()">
            <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><path d="M15 3H6C4.9 3 4 3.9 4 5V19C4 20.1 4.9 21 6 21H15M10 12H20M20 12L16.5 8.5M20 12L16.5 15.5" stroke="#ff5e7e" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            <span>Cerrar sesión</span>
        </div>
    </aside>

    <!-- ================= APP PRINCIPAL ================= -->
    <div id="app-container">
        <header class="top-bar">
            <div style="display:flex; align-items:center; gap:8px;">
                <button type="button" class="circle-icon-btn" onclick="toggleDrawer(true)" title="Menú">
                    <span class="ico-svg" style="width:16px;height:16px;"><svg viewBox="0 0 24 24" fill="none"><path d="M4 6H20M4 12H20M4 18H20" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg></span>
                </button>
                <button type="button" onclick="goHomeFeed()" title="Inicio" style="background:none;border:none;cursor:pointer;display:inline-flex;align-items:center;gap:4px;padding:0;">
                    <span class="app-busco-title">Busco</span>
                    <span class="app-search-lens ico-svg">
                        <svg viewBox="0 0 24 24" fill="none">
                            <circle cx="11" cy="11" r="6.8" stroke="#38bdf8" stroke-width="2.3" fill="rgba(56,189,248,0.12)"/>
                            <path d="M16.2 16.2L21 21" stroke="#ffd700" stroke-width="2.6" stroke-linecap="round"/>
                        </svg>
                    </span>
                </button>
            </div>

            <div class="top-actions">
                <button type="button" class="circle-icon-btn" onclick="openNotifInbox()" title="Notificaciones">
                    <span class="ico-svg" style="width:17px;height:17px;"><svg viewBox="0 0 24 24" fill="none"><path d="M12 20.5C12 20.5 3.5 14.8 3.5 8.8C3.5 6.1 5.7 4 8.3 4C10 4 11.4 4.8 12 6C12.6 4.8 14 4 15.7 4C18.3 4 20.5 6.1 20.5 8.8C20.5 14.8 12 20.5 12 20.5Z" fill="none" stroke="#e5e7eb" stroke-width="1.9" stroke-linejoin="round"/></svg></span>
                    <span class="notif-bubble" id="bubble-reactions">0</span>
                </button>

                <button type="button" class="circle-icon-btn" onclick="openMessagesInbox()" title="Mensajes">
                    <span class="ico-svg" style="width:17px;height:17px;"><svg viewBox="0 0 24 24" fill="none"><path d="M4 5.5C4 4.1 5.1 3 6.5 3H17.5C18.9 3 20 4.1 20 5.5V14.5C20 15.9 18.9 17 17.5 17H9.2L5.2 20.5C4.6 21 3.7 20.6 3.7 19.8V5.5Z" fill="none" stroke="#e5e7eb" stroke-width="1.9" stroke-linejoin="round"/></svg></span>
                    <span class="notif-bubble" id="bubble-messages">0</span>
                </button>
            </div>
        </header>

        <div id="home-top-extras" class="visible">
            <div class="stories-row" id="storiesRow"></div>
            <div class="online-strip" id="onlineStrip"></div>
        </div>

        <section id="view-feed" class="view-section active">
            <div class="card-box">
                <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px;">
                    <span style="font-weight:700; color:#ffd700;">¿Qué hay de nuevo?</span>
                    <button type="button" class="gold-btn" id="ai-assist-btn" style="padding:5px 11px; font-size:0.74rem;" onclick="assistPostWithAI()">✨ Mejorar con IA</button>
                </div>
                <textarea id="post-content" class="pill-input no-left" style="border-radius:16px; min-height:70px; margin-bottom:10px;" placeholder="Escribe lo que quieras compartir o una idea para que la IA la redacte..."></textarea>
                <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px;">
                    <label class="gold-btn" style="cursor:pointer;">
                        Foto miniatura
                        <input type="file" id="post-photo-input" accept="image/*" style="display:none;" onchange="handlePostPhoto(event)">
                    </label>
                    <span id="post-photo-status" style="font-size:0.74rem; color:var(--text-muted);">Sin foto</span>
                </div>
                <div class="fit-toggle-row" id="post-fit-row" style="display:none;">
                    <span>Ajuste de imagen:</span>
                    <div style="display:flex; gap:6px;">
                        <button type="button" class="react-chip" id="post-fit-screen-btn" style="border-color:#ffd700;color:#ffd700;" onclick="setPostFitMode('fit')">Ajustar a pantalla</button>
                        <button type="button" class="react-chip" id="post-fit-fill-btn" onclick="setPostFitMode('cover')">Rellenar</button>
                    </div>
                </div>
                <div class="media-preview-box" id="post-photo-box">
                    <img id="post-photo-preview" src="" class="fit-contain">
                </div>
                <button type="button" class="gold-btn" style="width:100%;" onclick="publishPost()">Publicar</button>
            </div>
            <div id="postsList"></div>
        </section>

        <section id="view-users" class="view-section">
            <h3 style="margin-bottom:12px; color:#ffd700;">Usuarios y Solicitudes</h3>
            <div id="usersList"></div>
        </section>

        <section id="view-profile" class="view-section">
            <div class="profile-banner-card">
                <div class="banner-dim-label">1500 × 500 px</div>
                <div class="cover-frame">
                    <img id="profileCoverImg" src="" style="display:none;">
                    <button type="button" class="edit-cover-btn" onclick="document.getElementById('file-cover-direct').click()">Editar portada</button>
                    <input type="file" id="file-cover-direct" accept="image/*" style="display:none;" onchange="openCropModal(event, 'cover')">
                </div>

                <div class="avatar-overlay-zone">
                    <div class="avatar-img" id="profileAvatarDisplay" style="font-size:1.7rem;">U</div>
                    <span class="online-dot" title="En línea"></span>
                    <button type="button" class="edit-avatar-pencil" onclick="document.getElementById('file-avatar-direct').click()" title="Ajustar foto de perfil">✎</button>
                    <input type="file" id="file-avatar-direct" accept="image/*" style="display:none;" onchange="openCropModal(event, 'avatar')">
                </div>

                <div style="text-align:center;">
                    <div style="font-weight:800; font-size:1.15rem;">
                        <span id="profileFullName">Usuario</span><span id="profileBadges"></span>
                    </div>
                    <div id="profileUsername" style="color:#ffd700; font-size:0.86rem; margin-top:2px;">@usuario</div>
                    <div id="profileRoleBadge"></div>
                    <div id="profileLocation" style="color:var(--text-muted); font-size:0.78rem; margin-top:4px;">Provincia, Municipio</div>
                </div>
            </div>

            <div class="card-box">
                <h4 style="margin-bottom:8px; color:#ffd700;">Nombre de usuario</h4>
                <input type="text" id="edit-username" class="pill-input no-left" style="margin-bottom:10px;" placeholder="@nuevo_usuario">
                <button type="button" class="gold-btn" style="width:100%;" onclick="saveUsernameOnly()">Guardar Usuario</button>
            </div>

            <div class="card-box">
                <h4 style="margin-bottom:8px; color:#ffd700;">Edad, provincia y municipio</h4>
                <input type="number" id="edit-age" class="pill-input no-left" style="margin-bottom:8px;" placeholder="Edad" min="16" max="99">
                <select id="edit-province" class="pill-select no-left" style="margin-bottom:8px;" onchange="loadEditMunicipalities()"></select>
                <select id="edit-municipality" class="pill-select no-left" style="margin-bottom:10px;"></select>
                <button type="button" class="gold-btn" style="width:100%;" onclick="saveProfileDetails()">Guardar datos</button>
            </div>

            <div class="card-box">
                <div style="font-size:0.72rem; font-weight:700; color:var(--text-muted); letter-spacing:0.6px; margin-bottom:6px;">INFORMACIÓN DE LA CUENTA</div>
                <div class="info-row"><span>Usuario</span><span id="info-user-val" style="color:var(--text-muted);">@usuario</span></div>
                <div class="info-row"><span>Correo</span><span id="info-email-val" style="color:var(--text-muted);">correo@ejemplo.com</span></div>
                <div class="info-row"><span>Unido</span><span id="info-joined-val" style="color:var(--text-muted);">28 nov. 2026</span></div>
            </div>

            <div class="card-box">
                <div style="font-size:0.72rem; font-weight:700; color:var(--text-muted); letter-spacing:0.6px;">APARIENCIA</div>
                <div style="font-weight:700; margin-top:6px;">Modo de color</div>
                <div class="seg-group">
                    <button type="button" class="seg-btn" id="theme-light-btn" onclick="setThemeMode('light')">Claro</button>
                    <button type="button" class="seg-btn active" id="theme-dark-btn" onclick="setThemeMode('dark')">Oscuro</button>
                </div>
            </div>
        </section>

        <section id="view-saved" class="view-section">
            <h3 style="margin-bottom:12px; color:#ffd700;">Publicaciones Guardadas</h3>
            <div id="savedPostsList"></div>
        </section>

        <section id="view-admin" class="view-section">
            <h3 style="margin-bottom:12px; color:#38bdf8;">Panel Administrativo</h3>
            <div class="card-box">
                <h4 style="margin-bottom:8px; color:#ffd700;">Reportes de Usuarios</h4>
                <div id="adminReportsList"></div>
            </div>
            <div class="card-box">
                <h4 style="margin-bottom:8px; color:#ffd700;">Moderación de Usuarios</h4>
                <div id="adminUsersList"></div>
            </div>
            <div class="card-box">
                <h4 style="margin-bottom:8px; color:#ffd700;">Moderación de Publicaciones</h4>
                <div id="adminPostsList"></div>
            </div>
        </section>

        <nav class="bottom-nav">
            <div class="nav-tab active" onclick="switchTab('feed', this)">
                <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><rect x="3" y="4" width="18" height="16" rx="2.5" stroke="currentColor" stroke-width="2"/><path d="M7 9H17M7 13H14M7 17H11" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg></span>
                <span>Inicio</span>
            </div>
            <div class="nav-tab" onclick="switchTab('users', this)">
                <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="9" cy="8" r="3.2" stroke="currentColor" stroke-width="2"/><path d="M3.5 19C3.5 16.2 6 14.2 9 14.2C12 14.2 14.5 16.2 14.5 19" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg></span>
                <span>Usuarios</span>
            </div>
            <div class="nav-tab" onclick="switchTab('profile', this)">
                <span class="ico-svg" style="width:18px;height:18px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="3" stroke="currentColor" stroke-width="2"/><path d="M12 2.5V5M12 19V21.5M2.5 12H5M19 12H21.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg></span>
                <span>Mi Perfil</span>
            </div>
        </nav>
    </div>

    <!-- ================= SELECTOR FLOTANTE DE REACCIONES TIPO FACEBOOK ================= -->
    <div id="fb-picker-popover" class="fb-picker-popover" onclick="event.stopPropagation()"></div>

    <!-- ================= MODAL CREAR ESTADO (24H) ================= -->
    <div id="create-story-modal" class="modal-overlay" onclick="if(event.target===this) goBackNav()">
        <div class="card-box" style="width:100%; max-width:390px;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
                <h3 style="color:#ffd700; font-size:1rem;">Nuevo Estado (24h)</h3>
                <button type="button" class="circle-icon-btn" onclick="goBackNav()">
                    <span class="ico-svg" style="width:14px;height:14px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 6L18 18M18 6L6 18" stroke="#ff5e7e" stroke-width="2.4" stroke-linecap="round"/></svg></span>
                </button>
            </div>
            <textarea id="story-text-input" class="pill-input no-left" style="border-radius:14px; min-height:70px; margin-bottom:10px;" placeholder="Escribe un estado rápido..."></textarea>
            <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px;">
                <label class="gold-btn" style="cursor:pointer;">
                    <span class="ico-svg" style="width:15px;height:15px;"><svg viewBox="0 0 24 24" fill="none"><rect x="3" y="5" width="18" height="14" rx="2.5" stroke="#ffd700" stroke-width="2"/><circle cx="8.5" cy="10" r="1.5" fill="#ffd700"/><path d="M5 17L10 12L13.5 15.5L16.5 12.5L19 15" stroke="#38bdf8" stroke-width="1.8" stroke-linecap="round"/></svg></span>
                    <span>Foto de estado</span>
                    <input type="file" id="story-photo-input" accept="image/*" style="display:none;" onchange="handleStoryPhoto(event)">
                </label>
                <span id="story-photo-status" style="font-size:0.74rem; color:var(--text-muted);">Sin foto</span>
            </div>
            <div class="fit-toggle-row" id="story-fit-row" style="display:none;">
                <span>Ajuste de foto:</span>
                <div style="display:flex; gap:6px;">
                    <button type="button" class="react-chip" id="story-fit-screen-btn" style="border-color:#ffd700;color:#ffd700;" onclick="setStoryFitMode('fit')">Ajustar a pantalla</button>
                    <button type="button" class="react-chip" id="story-fit-fill-btn" onclick="setStoryFitMode('cover')">Rellenar</button>
                </div>
            </div>
            <div class="media-preview-box" id="story-photo-box">
                <img id="story-photo-preview" src="" class="fit-contain">
            </div>
            <button type="button" class="gold-btn" style="width:100%;" onclick="publishStory()">Publicar Estado</button>
        </div>
    </div>

    <!-- ================= MODAL VER ESTADO ================= -->
    <div id="view-story-modal" class="modal-overlay" onclick="if(event.target===this) goBackNav()">
        <div class="card-box story-viewer-box" id="story-viewer-card"></div>
    </div>

    <!-- ================= BOTÓN FLOTANTE Y VENTANA TECHDEV IA ================= -->
    <div id="techdev-fab-wrap">
        <button type="button" class="techdev-hide-chip" onclick="hideTechDevBot(event)" title="Ocultar botón TechDev">✕</button>
        <button type="button" class="techdev-robot-btn" id="techdev-robot-btn" title="TechDev IA (mantén presionado para mover)">
            <svg viewBox="0 0 64 64" width="32" height="32" fill="none">
                <line x1="32" y1="5" x2="32" y2="14" stroke="#38bdf8" stroke-width="2.8" stroke-linecap="round"/>
                <circle class="robot-antenna-tip" cx="32" cy="4.5" r="3.4" fill="#ffd700"/>
                <rect x="8" y="25" width="5" height="12" rx="2.5" fill="#1e293b" stroke="#38bdf8" stroke-width="1.8"/>
                <rect x="51" y="25" width="5" height="12" rx="2.5" fill="#1e293b" stroke="#38bdf8" stroke-width="1.8"/>
                <rect x="13" y="14" width="38" height="34" rx="13" fill="#162032" stroke="#38bdf8" stroke-width="2.4"/>
                <rect x="18" y="19" width="28" height="24" rx="9" fill="#090d16"/>
                <g class="robot-eye-group">
                    <circle cx="26.5" cy="29" r="3.6" fill="#38bdf8"/>
                    <circle cx="25.3" cy="27.6" r="1.2" fill="#ffffff"/>
                    <circle cx="37.5" cy="29" r="3.6" fill="#38bdf8"/>
                    <circle cx="36.3" cy="27.6" r="1.2" fill="#ffffff"/>
                </g>
                <circle cx="21.5" cy="33.5" r="2" fill="#ff5e7e" opacity="0.72"/>
                <circle cx="42.5" cy="33.5" r="2" fill="#ff5e7e" opacity="0.72"/>
                <g class="robot-smile">
                    <path d="M25.5 35.5C27.2 39.2 36.8 39.2 38.5 35.5" stroke="#ffd700" stroke-width="2.6" stroke-linecap="round" fill="none"/>
                </g>
            </svg>
        </button>
    </div>

    <button type="button" id="techdev-restore-chip" onclick="restoreTechDevBot()" title="Mostrar TechDev IA">
        <span>TechDev</span>
    </button>

    <div id="techdev-chat-window">
        <div class="techdev-win-header">
            <div style="display:flex; align-items:center; gap:8px;">
                <div>
                    <div style="font-weight:800; font-size:0.88rem; color:#7dd3fc;">TechDev</div>
                    <div style="font-size:0.68rem; color:#9ca3af;">Asistente IA • Toca fuera para ocultar</div>
                </div>
            </div>
            <button type="button" class="circle-icon-btn" style="width:28px; height:28px;" onclick="goBackNav()" title="Cerrar chat">✕</button>
        </div>
        <div class="techdev-win-msgs" id="techdev-msgs">
            <div class="td-msg td-msg-bot">Hola, soy <b>TechDev</b>. ¿En qué te ayudo hoy?</div>
        </div>
        <div class="techdev-win-input-bar">
            <input type="text" id="techdev-input" class="pill-input no-left" style="padding:8px 12px; font-size:0.8rem; margin:0; flex:1;" placeholder="Pregúntale a TechDev..." onkeypress="if(event.key==='Enter') sendTechDevMessage()">
            <button type="button" class="gold-btn" id="techdev-send-btn" style="padding:7px 11px; font-size:0.74rem;" onclick="sendTechDevMessage()">Enviar</button>
        </div>
    </div>

    <!-- HOJA INFERIOR COMPARTIR -->
    <div id="share-sheet-backdrop" class="share-sheet-backdrop" onclick="if(event.target===this) goBackNav()">
        <div class="share-sheet-box">
            <div class="share-sheet-handle"></div>
            <div class="share-sheet-title">Compartir</div>
            <div class="share-sheet-card">
                <button type="button" class="share-sheet-row" onclick="shareSheetRepost()">
                    <span class="ico-svg" style="width:20px;height:20px;">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M17 2L21 6L17 10M21 6H7C4.8 6 3 7.8 3 10V11M7 22L3 18L7 14M3 18H17C19.2 18 21 16.2 21 14V13" stroke="#ffd700" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </span>
                    <span>Repostear en mi perfil</span>
                </button>
                <button type="button" class="share-sheet-row" onclick="shareSheetNative()">
                    <span class="ico-svg" style="width:20px;height:20px;">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M12 15V3M12 3L7.5 7.5M12 3L16.5 7.5" stroke="#e5e7eb" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
                            <path d="M5 13V19C5 20.1 5.9 21 7 21H17C18.1 21 19 20.1 19 19V13" stroke="#e5e7eb" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </span>
                    <span>Compartir enlace</span>
                </button>
                <button type="button" class="share-sheet-row" onclick="shareSheetCopyLink()">
                    <span class="ico-svg" style="width:20px;height:20px;">
                        <svg viewBox="0 0 24 24" fill="none">
                            <rect x="9" y="9" width="11" height="11" rx="2.2" stroke="#e5e7eb" stroke-width="1.9"/>
                            <path d="M5 15H4.5C3.7 15 3 14.3 3 13.5V4.5C3 3.7 3.7 3 4.5 3H13.5C14.3 3 15 3.7 15 4.5V5" stroke="#e5e7eb" stroke-width="1.9" stroke-linecap="round"/>
                        </svg>
                    </span>
                    <span>Copiar enlace</span>
                </button>
                <button type="button" class="share-sheet-row" onclick="shareSheetSendMessage()">
                    <span class="ico-svg" style="width:20px;height:20px;">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M22 2L11 13" stroke="#e5e7eb" stroke-width="1.9" stroke-linecap="round"/>
                            <path d="M22 2L15 22L11 13L2 9L22 2Z" stroke="#e5e7eb" stroke-width="1.9" stroke-linejoin="round" fill="none"/>
                        </svg>
                    </span>
                    <span>Enviar por Mensaje</span>
                </button>
            </div>
            <button type="button" class="share-sheet-cancel" onclick="goBackNav()">Cancelar</button>
        </div>
    </div>

    <div id="crop-modal" class="modal-overlay" onclick="if(event.target===this) goBackNav()">
        <div class="card-box" style="width:100%; max-width:400px;">
            <h3 id="crop-title" style="margin-bottom:8px; color:#ffd700;">Ajustar Imagen</h3>
            <p style="font-size:0.76rem; color:var(--text-muted); margin-bottom:8px;">Arrastra la imagen o usa el zoom para elegir la parte visible.</p>
            <div class="crop-stage" id="crop-stage">
                <img id="crop-img" src="">
            </div>
            <label style="font-size:0.76rem; color:var(--text-muted);">Zoom:</label>
            <input type="range" id="crop-zoom" min="1" max="3" step="0.05" value="1.1" style="width:100%; margin:6px 0 12px;" oninput="applyCropTransform()">
            <div style="display:flex; gap:8px;">
                <button type="button" class="gold-btn" style="flex:1;" onclick="confirmCropSave()">Aplicar y Guardar</button>
                <button type="button" class="gold-btn" style="border-color:#666; color:#ccc;" onclick="goBackNav()">Cancelar</button>
            </div>
        </div>
    </div>

    <div id="search-modal" class="modal-overlay" onclick="if(event.target===this) goBackNav()">
        <div class="card-box" style="width:100%; max-width:420px; max-height:84vh; overflow-y:auto;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
                <h3 style="color:#ffd700;">Buscar 🔎</h3>
                <button type="button" class="circle-icon-btn" onclick="goBackNav()">✕</button>
            </div>
            <select id="search-filter" class="pill-select no-left" style="margin-bottom:8px;" onchange="runSearchFilter()">
                <option value="all">Filtro: Todo</option>
                <option value="users">Filtro: Usuarios</option>
                <option value="posts">Filtro: Publicaciones</option>
            </select>
            <div style="display:flex; gap:6px; margin-bottom:10px; align-items:center;">
                <input type="text" id="search-query" class="pill-input no-left" style="margin:0; flex:1;" placeholder="Escribe usuario, nombre o palabra..." oninput="runSearchFilter()">
                <button type="button" class="gold-btn" id="ai-search-btn" style="padding:8px 11px; font-size:0.74rem; flex-shrink:0;" onclick="assistSearchWithAI()">✨ IA</button>
            </div>
            <div id="search-results"></div>
        </div>
    </div>

    <div id="tray-modal" class="modal-overlay" onclick="if(event.target===this) goBackNav()">
        <div class="card-box" style="width:100%; max-width:420px; max-height:82vh; overflow-y:auto;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
                <h3 id="tray-title" style="color:#ffd700; flex:1; margin:0;">Actividad</h3>
                <button type="button" class="circle-icon-btn" onclick="goBackNav()">✕</button>
            </div>
            <div id="tray-body"></div>
        </div>
    </div>

    <div id="messages-inbox" class="msg-inbox">
        <div class="msg-inbox-header">
            <button type="button" class="circle-icon-btn" onclick="goBackNav()" title="Volver atrás">
                <span class="ico-svg" style="width:15px;height:15px;"><svg viewBox="0 0 24 24" fill="none"><path d="M15 18L9 12L15 6" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
            <span class="msg-inbox-title">Mensajes</span>
            <button type="button" class="circle-icon-btn" onclick="openNewMessagePicker()" title="Nuevo mensaje">
                <span class="ico-svg" style="width:16px;height:16px;"><svg viewBox="0 0 24 24" fill="none"><path d="M4 19L5.5 13.5L16.5 2.5C17.3 1.7 18.7 1.7 19.5 2.5C20.3 3.3 20.3 4.7 19.5 5.5L8.5 16.5L3 18L4 19Z" stroke="#e5e7eb" stroke-width="1.9" stroke-linejoin="round"/><path d="M14.5 4.5L19.5 9.5" stroke="#38bdf8" stroke-width="1.7" stroke-linecap="round"/></svg></span>
            </button>
        </div>
        <div id="messages-inbox-list" style="flex:1; overflow-y:auto;"></div>
        <input type="text" class="msg-search-bar" id="msg-search-input" placeholder="Buscar conversaciones" oninput="filterMsgInbox()">
    </div>

    <div id="user-profile-modal" class="modal-overlay user-profile-modal" onclick="if(event.target===this) goBackNav()">
        <div style="width:100%; max-width:420px; position:relative;">
            <button type="button" class="circle-icon-btn" style="position:absolute; top:10px; left:10px; z-index:5; background:rgba(0,0,0,0.55);" onclick="goBackNav()">
                <span class="ico-svg" style="width:15px;height:15px;"><svg viewBox="0 0 24 24" fill="none"><path d="M15 18L9 12L15 6" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
            <div id="user-profile-body"></div>
        </div>
    </div>

    <div id="chat-modal" class="chat-modal">
        <div class="top-bar">
            <div style="display:flex; align-items:center; gap:8px;">
                <button type="button" class="circle-icon-btn" onclick="goBackNav()" title="Volver atrás">
                    <span class="ico-svg" style="width:15px;height:15px;"><svg viewBox="0 0 24 24" fill="none"><path d="M15 18L9 12L15 6" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
                </button>
                <span id="chat-with-title" style="font-weight:700; color:#ffd700;">Chat Privado</span>
            </div>
            <button type="button" class="circle-icon-btn" onclick="closeChatForBoth()" title="Cerrar chat para ambos">
                <span class="ico-svg" style="width:16px;height:16px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 6L18 18M18 6L6 18" stroke="#ff5e7e" stroke-width="2.6" stroke-linecap="round"/></svg></span>
            </button>
        </div>

        <div class="chat-messages" id="chat-messages"></div>
        <div class="emoji-picker-strip" id="chat-emoji-strip"></div>

        <div style="display:flex; gap:6px; padding:10px; background:var(--card-dark); border-top:1px solid rgba(255,255,255,0.08); align-items:center;">
            <label class="circle-icon-btn" style="cursor:pointer;" title="Enviar foto">
                <span class="ico-svg" style="width:17px;height:17px;"><svg viewBox="0 0 24 24" fill="none"><rect x="3" y="5" width="18" height="14" rx="2.5" stroke="#ffd700" stroke-width="2"/><circle cx="8.5" cy="10" r="1.5" fill="#ffd700"/><path d="M5 17L10 12L13.5 15.5L16.5 12.5L19 15" stroke="#38bdf8" stroke-width="1.8" stroke-linecap="round"/></svg></span>
                <input type="file" id="chat-photo-input" accept="image/*" style="display:none;" onchange="handleChatPhoto(event)">
            </label>
            <button type="button" class="gold-btn" id="ai-chat-btn" style="padding:7px 9px; font-size:0.72rem; flex-shrink:0;" onclick="assistChatWithAI()" title="Sugerir respuesta con IA">✨ IA</button>
            <input type="text" id="chat-input" class="pill-input no-left" style="margin:0; flex:1;" placeholder="Escribe un mensaje..." onkeypress="if(event.key==='Enter') sendChatMessage()">
            <button type="button" class="gold-btn" onclick="sendChatMessage()">Enviar</button>
        </div>
    </div>

    <script>
        const EYE_OPEN_SVG = `<svg viewBox="0 0 24 24" width="18" height="18" fill="none"><path d="M2.5 12C4.6 7.8 8 5.5 12 5.5C16 5.5 19.4 7.8 21.5 12C19.4 16.2 16 18.5 12 18.5C8 18.5 4.6 16.2 2.5 12Z" stroke="#ffd700" stroke-width="2"/><circle cx="12" cy="12" r="3" fill="#ffd700"/></svg>`;
        const EYE_CLOSED_SVG = `<svg viewBox="0 0 24 24" width="18" height="18" fill="none"><path d="M3 3L21 21M10.6 6.1C11 6 11.5 6 12 6C16 6 19.4 8.2 21.5 12C20.6 13.7 19.5 15.1 18.1 16.1M6.4 8.5C4.8 9.6 3.5 11.1 2.5 12.8C4.6 16.6 8 18.8 12 18.8C13.6 18.8 15.1 18.4 16.4 17.7" stroke="#ffd700" stroke-width="2" stroke-linecap="round"/></svg>`;

        const SVG_EYE_REAL = `<svg viewBox="0 0 24 24" fill="none"><path d="M2.5 12C4.6 7.8 8 5.5 12 5.5C16 5.5 19.4 7.8 21.5 12C19.4 16.2 16 18.5 12 18.5C8 18.5 4.6 16.2 2.5 12Z" stroke="#38bdf8" stroke-width="1.9"/><circle cx="12" cy="12" r="2.8" fill="#ffd700"/></svg>`;
        const SVG_REACTION_COUNTER = `<svg viewBox="0 0 24 24" fill="none"><path d="M12 20.5C12 20.5 3.5 14.8 3.5 8.8C3.5 6.1 5.7 4 8.3 4C10 4 11.4 4.8 12 6C12.6 4.8 14 4 15.7 4C18.3 4 20.5 6.1 20.5 8.8C20.5 14.8 12 20.5 12 20.5Z" fill="url(#heartGrad)"/></svg>`;
        const SVG_TRASH_REAL = `<svg viewBox="0 0 24 24" fill="none"><path d="M4 7H20M9 7V5C9 4.4 9.4 4 10 4H14C14.6 4 15 4.4 15 5V7M6 7L7 19C7 20.1 7.9 21 9 21H15C16.1 21 17 20.1 17 19L18 7" stroke="#fca5a5" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const SVG_PLUS_REAL = `<svg viewBox="0 0 24 24" fill="none"><path d="M12 5V19M5 12H19" stroke="#111827" stroke-width="2.5" stroke-linecap="round"/></svg>`;
        const SVG_CLOCK_24H = `<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="8.5" stroke="#ffd700" stroke-width="1.9"/><path d="M12 7.5V12L15.2 13.8" stroke="#38bdf8" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

        const ICON_BLUE_VERIFIED = `<svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 1.8L14.2 3.2L16.9 2.9L17.6 5.5L20.2 6.6L19.5 9.3L21.2 11.5L19.5 13.7L20.2 16.4L17.6 17.5L16.9 20.1L14.2 19.8L12 21.2L9.8 19.8L7.1 20.1L6.4 17.5L3.8 16.4L4.5 13.7L2.8 11.5L4.5 9.3L3.8 6.6L6.4 5.5L7.1 2.9L9.8 3.2L12 1.8Z" fill="#3b82f6" stroke="#60a5fa" stroke-width="0.7"/><path d="M8 12.1L10.6 14.7L16.2 9.1" stroke="#ffffff" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>`;
        const ICON_GOLD_CROWN = `<svg viewBox="0 0 28 24" width="22" height="19" fill="none">
            <path d="M4.5 17.5C8.5 19.3 19.5 19.3 23.5 17.5V20.2C19.5 21.8 8.5 21.8 4.5 20.2V17.5Z" fill="url(#velvetBase)"/>
            <path d="M3 16.8L5.2 6.8L9.6 12.2L14 4.2L18.4 12.2L22.8 6.8L25 16.8C19.5 18.4 8.5 18.4 3 16.8Z" fill="url(#crownMetalVert)" stroke="#92400e" stroke-width="0.85" stroke-linejoin="round"/>
            <path d="M4.6 16.1L6.2 9.1L9.7 13.4L14 5.8L18.3 13.4L21.8 9.1L23.4 16.1C18.5 17.3 9.5 17.3 4.6 16.1Z" stroke="#fffbeb" stroke-width="0.55" stroke-opacity="0.75" fill="none"/>
            <rect x="3.4" y="16.4" width="21.2" height="2.6" rx="1.2" fill="url(#goldGrad)" stroke="#78350f" stroke-width="0.7"/>
            <line x1="5" y1="17.1" x2="23" y2="17.1" stroke="#fef9c3" stroke-width="0.55" stroke-opacity="0.8"/>
            <circle cx="5.2" cy="5.8" r="2.1" fill="url(#goldGrad)" stroke="#78350f" stroke-width="0.7"/>
            <circle cx="4.6" cy="5.2" r="0.65" fill="#ffffff"/>
            <circle cx="14" cy="3.3" r="2.4" fill="url(#goldGrad)" stroke="#78350f" stroke-width="0.7"/>
            <circle cx="13.2" cy="2.5" r="0.75" fill="#ffffff"/>
            <circle cx="22.8" cy="5.8" r="2.1" fill="url(#goldGrad)" stroke="#78350f" stroke-width="0.7"/>
            <circle cx="22.2" cy="5.2" r="0.65" fill="#ffffff"/>
            <ellipse cx="14" cy="14.2" rx="1.9" ry="2.2" fill="url(#rubyGem)" stroke="#78350f" stroke-width="0.65"/>
            <ellipse cx="13.4" cy="13.5" rx="0.55" ry="0.7" fill="#ffffff" opacity="0.85"/>
            <circle cx="9.2" cy="14.5" r="1.45" fill="url(#emeraldGem)" stroke="#78350f" stroke-width="0.6"/>
            <circle cx="18.8" cy="14.5" r="1.45" fill="url(#sapphireGem)" stroke="#78350f" stroke-width="0.6"/>
        </svg>`;
        const ICON_GOLD_VERIFIED = `<svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 1.8L14.2 3.2L16.9 2.9L17.6 5.5L20.2 6.6L19.5 9.3L21.2 11.5L19.5 13.7L20.2 16.4L17.6 17.5L16.9 20.1L14.2 19.8L12 21.2L9.8 19.8L7.1 20.1L6.4 17.5L3.8 16.4L4.5 13.7L2.8 11.5L4.5 9.3L3.8 6.6L6.4 5.5L7.1 2.9L9.8 3.2L12 1.8Z" fill="#f5c518" stroke="#eab308" stroke-width="0.6"/><path d="M8 12.1L10.6 14.7L16.2 9.1" stroke="#1a1a1a" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>`;

        const ADMIN_BADGES_SVG = `<span class="badge-group" title="Administrador">
            <span class="role-anim-label role-admin-label">Administrador</span>
            <span class="ico-svg" style="width:18px;height:18px;margin-left:2px;">${ICON_BLUE_VERIFIED}</span>
            <span class="ico-svg crown-real" style="width:22px;height:19px;">${ICON_GOLD_CROWN}</span>
        </span>`;
        const COLLAB_BADGE_SVG = `<span class="badge-group" title="Colaborador">
            <span class="role-anim-label role-collab-label">Colaborador</span>
            <span class="ico-svg" style="width:18px;height:18px;margin-left:2px;">${ICON_GOLD_VERIFIED}</span>
        </span>`;

        // Emojis animados tipo Facebook (Like, Me encanta, Me divierte, Me asombra, Fuego)
        const FB_REACTIONS = {
            like: {
                label: "Me gusta",
                color: "#3b82f6",
                svg: `<svg viewBox="0 0 28 28"><circle cx="14" cy="14" r="13" fill="#2563eb"/><path d="M9.5 13.5H11.5V20.5H9.5C9 20.5 8.5 20 8.5 19.5V14.5C8.5 14 9 13.5 9.5 13.5ZM13 13.3L15.4 8.2C15.7 7.6 16.6 7.8 16.6 8.5V12.2H19.8C20.6 12.2 21.1 12.9 20.9 13.6L19.5 19.3C19.3 20 18.7 20.5 18 20.5H13V13.3Z" fill="#ffffff"/></svg>`
            },
            love: {
                label: "Me encanta",
                color: "#f43f5e",
                svg: `<svg viewBox="0 0 28 28"><circle cx="14" cy="14" r="13" fill="#f43f5e"/><path d="M14 21.2C14 21.2 7.5 16.8 7.5 11.8C7.5 9.6 9.2 8 11.2 8C12.5 8 13.5 8.6 14 9.5C14.5 8.6 15.5 8 16.8 8C18.8 8 20.5 9.6 20.5 11.8C20.5 16.8 14 21.2 14 21.2Z" fill="#ffffff"/></svg>`
            },
            haha: {
                label: "Me divierte",
                color: "#facc15",
                svg: `<svg viewBox="0 0 28 28"><circle cx="14" cy="14" r="13" fill="#facc15"/><ellipse cx="10.2" cy="11.5" rx="1.8" ry="1.2" fill="#1f2937"/><ellipse cx="17.8" cy="11.5" rx="1.8" ry="1.2" fill="#1f2937"/><path d="M8.8 15.5C9.7 19.3 18.3 19.3 19.2 15.5Z" fill="#1f2937"/><path d="M10.4 17.5C11.8 18.7 16.2 18.7 17.6 17.5Z" fill="#fb7185"/></svg>`
            },
            wow: {
                label: "Me asombra",
                color: "#f59e0b",
                svg: `<svg viewBox="0 0 28 28"><circle cx="14" cy="14" r="13" fill="#fbbf24"/><circle cx="10.2" cy="11.2" r="1.7" fill="#1f2937"/><circle cx="17.8" cy="11.2" r="1.7" fill="#1f2937"/><ellipse cx="14" cy="17.5" rx="2.5" ry="3.2" fill="#1f2937"/></svg>`
            },
            fire: {
                label: "Fuego",
                color: "#fb923c",
                svg: `<svg viewBox="0 0 28 28"><circle cx="14" cy="14" r="13" fill="#ea580c"/><path d="M14.5 6.5C14.5 6.5 19.5 10.2 19.5 15.2C19.5 18.5 17 21.2 13.6 21.2C10.2 21.2 8.2 18.8 8.2 15.8C8.2 13.4 9.9 11.5 11.2 10.6C11 12.2 11.8 13.2 12.7 13.2C12.2 10.5 13.4 8 14.5 6.5Z" fill="#fef08a"/></svg>`
            }
        };

        let pickerTarget = null;
        function openReactionPicker(anchorEl, targetType, targetId) {
            const pop = document.getElementById("fb-picker-popover");
            if (pickerTarget && pickerTarget.type === targetType && pickerTarget.id === targetId && pop.classList.contains("open")) {
                closeReactionPicker();
                return;
            }
            pickerTarget = { type: targetType, id: targetId };
            pop.innerHTML = Object.keys(FB_REACTIONS).map(k => `
                <button type="button" class="fb-picker-btn" title="${FB_REACTIONS[k].label}" onclick="selectPickedReaction('${k}')">
                    <span class="fb-react-emoji">${FB_REACTIONS[k].svg}</span>
                </button>
            `).join("");
            const rect = anchorEl.getBoundingClientRect();
            pop.classList.add("open");
            const popW = pop.offsetWidth || 200;
            const left = Math.min(Math.max(10, rect.left), window.innerWidth - popW - 10);
            const top = Math.max(12, rect.top - 50);
            pop.style.left = left + "px";
            pop.style.top = top + "px";
        }
        function closeReactionPicker() {
            document.getElementById("fb-picker-popover").classList.remove("open");
            pickerTarget = null;
        }
        async function selectPickedReaction(reactionKey) {
            if (!pickerTarget) return;
            const { type, id } = pickerTarget;
            closeReactionPicker();
            if (type === "post") {
                await reactPost(id, reactionKey, null);
            } else if (type === "message") {
                await reactToChatMsg(id, reactionKey);
            } else if (type === "story") {
                await reactToStory(id, reactionKey);
            }
        }
        document.addEventListener("click", (e) => {
            if (!e.target.closest("#fb-picker-popover") && !e.target.closest("[data-rx-trigger]")) {
                closeReactionPicker();
            }
        });

        let navStack = ["tab:feed"];
        function pushNavState(entry) {
            navStack.push(entry);
            try { history.pushState({ buscoNav: entry, idx: navStack.length }, ""); } catch (e) {}
        }
        function goBackNav() {
            if (closeTopOverlayOrDrawer()) {
                if (navStack.length > 1) navStack.pop();
                try { history.replaceState({ buscoNav: navStack[navStack.length - 1] || "tab:feed", idx: navStack.length }, ""); } catch (e) {}
                return;
            }
            if (window.history && history.length > 1) {
                history.back();
            }
        }
        function closeTopOverlayOrDrawer() {
            closeReactionPicker();
            if (document.getElementById("share-sheet-backdrop").classList.contains("open")) {
                document.getElementById("share-sheet-backdrop").classList.remove("open"); return true;
            }
            if (document.getElementById("create-story-modal").style.display === "flex") {
                document.getElementById("create-story-modal").style.display = "none"; return true;
            }
            if (document.getElementById("view-story-modal").style.display === "flex") {
                activeStoryId = null;
                document.getElementById("view-story-modal").style.display = "none"; return true;
            }
            if (document.getElementById("crop-modal").style.display === "flex") {
                document.getElementById("crop-modal").style.display = "none"; return true;
            }
            if (document.getElementById("search-modal").style.display === "flex") {
                document.getElementById("search-modal").style.display = "none"; return true;
            }
            if (document.getElementById("tray-modal").style.display === "flex") {
                document.getElementById("tray-modal").style.display = "none"; return true;
            }
            if (document.getElementById("user-profile-modal").style.display === "flex") {
                activeProfileUserId = null;
                document.getElementById("user-profile-modal").style.display = "none"; return true;
            }
            if (document.getElementById("chat-modal").style.display === "flex") {
                activeChatUserId = null;
                document.getElementById("chat-modal").style.display = "none"; return true;
            }
            if (document.getElementById("messages-inbox").classList.contains("open")) {
                document.getElementById("messages-inbox").classList.remove("open"); return true;
            }
            if (document.getElementById("techdev-chat-window").classList.contains("open")) {
                document.getElementById("techdev-chat-window").classList.remove("open"); return true;
            }
            if (document.getElementById("drawer-panel").classList.contains("open")) {
                document.getElementById("drawer-backdrop").style.display = "none";
                document.getElementById("drawer-panel").classList.remove("open"); return true;
            }
            return false;
        }
        function handlePopstateInternal() {
            if (closeTopOverlayOrDrawer()) return;
            if (navStack.length > 1) {
                navStack.pop();
                const prev = navStack[navStack.length - 1] || "tab:feed";
                const tabName = prev.startsWith("tab:") ? prev.slice(4) : "feed";
                const tabs = document.querySelectorAll(".nav-tab");
                const idx = tabName === "feed" ? 0 : (tabName === "users" ? 1 : (tabName === "profile" ? 2 : -1));
                switchTab(tabName, idx >= 0 ? tabs[idx] : null, false);
            }
        }
        window.addEventListener("popstate", () => handlePopstateInternal());
        try { history.replaceState({ buscoNav: "tab:feed", idx: 1 }, ""); } catch (e) {}

        function playRealtimeSound(type) {
            try {
                const AudioCtx = window.AudioContext || window.webkitAudioContext;
                if (!AudioCtx) return;
                const ctx = new AudioCtx();
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();
                osc.connect(gain); gain.connect(ctx.destination);
                if (type === "login") {
                    osc.type = "triangle"; osc.frequency.setValueAtTime(523.25, ctx.currentTime);
                    osc.frequency.exponentialRampToValueAtTime(783.99, ctx.currentTime + 0.18);
                } else {
                    osc.type = "sine"; osc.frequency.setValueAtTime(659.25, ctx.currentTime);
                    osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.14);
                }
                gain.gain.setValueAtTime(0.12, ctx.currentTime);
                gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.22);
                osc.start(); osc.stop(ctx.currentTime + 0.23);
            } catch (e) {}
        }

        document.querySelectorAll(".eye-toggle-btn").forEach(btn => { btn.innerHTML = EYE_OPEN_SVG; });

        const emojiStripEl = document.getElementById("chat-emoji-strip");
        Object.keys(FB_REACTIONS).forEach(k => {
            const b = document.createElement("button");
            b.type = "button"; b.className = "react-chip";
            b.innerHTML = `<span class="fb-react-emoji">${FB_REACTIONS[k].svg}</span><span>${FB_REACTIONS[k].label}</span>`;
            b.onclick = () => {
                const inp = document.getElementById("chat-input");
                inp.value = (inp.value + " :" + k + ":").trim(); inp.focus();
            };
            emojiStripEl.appendChild(b);
        });

        function renderRealTokens(text) {
            if (!text) return "";
            let safe = text.replace(/</g, "&lt;").replace(/>/g, "&gt;");
            Object.keys(FB_REACTIONS).forEach(k => {
                safe = safe.split(":" + k + ":").join(`<span class="fb-react-emoji fb-react-burst" style="vertical-align:middle;">${FB_REACTIONS[k].svg}</span>`);
            });
            return safe;
        }

        function createThumbnailDataUrl(file, maxSide, quality, callback) {
            const reader = new FileReader();
            reader.onload = () => {
                const img = new Image();
                img.onload = () => {
                    let w = img.width, h = img.height;
                    if (w > h && w > maxSide) { h = Math.round((h * maxSide) / w); w = maxSide; }
                    else if (h >= w && h > maxSide) { w = Math.round((w * maxSide) / h); h = maxSide; }
                    const canvas = document.createElement("canvas");
                    canvas.width = w; canvas.height = h;
                    canvas.getContext("2d").drawImage(img, 0, 0, w, h);
                    callback(canvas.toDataURL("image/jpeg", quality));
                };
                img.src = reader.result;
            };
            reader.readAsDataURL(file);
        }

        let cropType = "avatar", cropOffsetX = 0, cropOffsetY = 0, cropDragging = false, cropStartX = 0, cropStartY = 0;
        function openCropModal(e, type) {
            const file = e.target.files[0];
            if (!file) return;
            cropType = type; cropOffsetX = 0; cropOffsetY = 0;
            document.getElementById("crop-zoom").value = 1.1;
            document.getElementById("crop-title").innerText = type === "cover" ? "Ajustar Foto de Portada" : "Ajustar Foto de Perfil";
            const reader = new FileReader();
            reader.onload = () => {
                const img = document.getElementById("crop-img");
                img.src = reader.result;
                img.style.width = type === "cover" ? "100%" : "200px";
                img.style.height = "auto";
                applyCropTransform();
                document.getElementById("crop-modal").style.display = "flex";
                pushNavState("modal:crop");
            };
            reader.readAsDataURL(file);
            e.target.value = "";
        }
        function applyCropTransform() {
            const z = document.getElementById("crop-zoom").value;
            document.getElementById("crop-img").style.transform = `translate(${cropOffsetX}px, ${cropOffsetY}px) scale(${z})`;
        }
        const cropStageEl = document.getElementById("crop-stage");
        cropStageEl.addEventListener("pointerdown", (e) => { cropDragging = true; cropStartX = e.clientX - cropOffsetX; cropStartY = e.clientY - cropOffsetY; });
        window.addEventListener("pointermove", (e) => { if (!cropDragging) return; cropOffsetX = e.clientX - cropStartX; cropOffsetY = e.clientY - cropStartY; applyCropTransform(); });
        window.addEventListener("pointerup", () => { cropDragging = false; });
        async function confirmCropSave() {
            const img = document.getElementById("crop-img");
            const z = parseFloat(document.getElementById("crop-zoom").value || 1);
            const outW = cropType === "cover" ? 750 : 320;
            const outH = cropType === "cover" ? 250 : 320;
            const canvas = document.createElement("canvas");
            canvas.width = outW; canvas.height = outH;
            const ctx = canvas.getContext("2d");
            ctx.fillStyle = "#111"; ctx.fillRect(0, 0, outW, outH);
            const scaleRatio = outW / cropStageEl.clientWidth;
            const drawW = img.clientWidth * z * scaleRatio;
            const drawH = (img.clientHeight || cropStageEl.clientHeight) * z * scaleRatio;
            const dx = (outW - drawW) / 2 + cropOffsetX * scaleRatio;
            const dy = (outH - drawH) / 2 + cropOffsetY * scaleRatio;
            ctx.drawImage(img, dx, dy, drawW, drawH);
            const dataUrl = canvas.toDataURL("image/jpeg", 0.78);
            const payload = cropType === "avatar" ? { avatar: dataUrl } : { cover: dataUrl };
            await fetch("/api/profile/update", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload) });
            goBackNav();
            refreshState();
        }

        const PROVINCIAS_MUNICIPIOS = {
            "Pinar del Río": ["Consolación del Sur", "Guane", "La Palma", "Los Palacios", "Mantua", "Minas de Matahambre", "Pinar del Río", "San Juan y Martínez", "San Luis", "Sandino", "Viñales"],
            "Artemisa": ["Alquízar", "Artemisa", "Bahía Honda", "Bauta", "Caimito", "Candelaria", "Guanajay", "Güira de Melena", "Mariel", "San Antonio de los Baños", "San Cristóbal"],
            "La Habana": ["Arroyo Naranjo", "Boyeros", "Centro Habana", "Cerro", "Cotorro", "Diez de Octubre", "Guanabacoa", "La Habana del Este", "La Habana Vieja", "La Lisa", "Marianao", "Playa", "Plaza de la Revolución", "Regla", "San Miguel del Padrón"],
            "Mayabeque": ["Batabanó", "Bejucal", "Güines", "Jaruco", "Madruga", "Melena del Sur", "Nueva Paz", "Quivicán", "San José de las Lajas", "San Nicolás", "Santa Cruz del Norte"],
            "Matanzas": ["Calimete", "Cárdenas", "Ciénaga de Zapata", "Colón", "Jagüey Grande", "Jovellanos", "Limonar", "Los Arabos", "Martí", "Matanzas", "Pedro Betancourt", "Perico", "Unión de Reyes"],
            "Cienfuegos": ["Abreus", "Aguada de Pasajeros", "Cienfuegos", "Cruces", "Cumanayagua", "Lajas", "Palmira", "Rodas"],
            "Villa Clara": ["Caibarién", "Camajuaní", "Cifuentes", "Corralillo", "Encrucijada", "Manicaragua", "Placetas", "Quemado de Güines", "Ranchuelo", "Remedios", "Sagua la Grande", "Santa Clara", "Santo Domingo"],
            "Sancti Spíritus": ["Cabaiguán", "Fomento", "Jatibonico", "La Sierpe", "Sancti Spíritus", "Taguasco", "Trinidad", "Yaguajay"],
            "Ciego de Ávila": ["Baraguá", "Bolivia", "Chambas", "Ciego de Ávila", "Ciro Redondo", "Florencia", "Majagua", "Morón", "Primero de Enero", "Venezuela"],
            "Camagüey": ["Camagüey", "Carlos Manuel de Céspedes", "Esmeralda", "Florida", "Guáimaro", "Jimaguayú", "Minas", "Najasa", "Nuevitas", "Santa Cruz del Sur", "Sibanicú", "Sierra de Cubitas", "Vertientes"],
            "Las Tunas": ["Amancio", "Colombia", "Jesús Menéndez", "Jobabo", "Las Tunas", "Majibacoa", "Manatí", "Puerto Padre"],
            "Holguín": ["Antilla", "Báguanos", "Banes", "Cacocum", "Calixto García", "Cueto", "Frank País", "Gibara", "Holguín", "Mayarí", "Moa", "Rafael Freyre", "Sagua de Tánamo", "Urbano Noris"],
            "Granma": ["Bartolomé Masó", "Bayamo", "Buey Arriba", "Campechuela", "Cauto Cristo", "Guisa", "Jiguaní", "Manzanillo", "Media Luna", "Niquero", "Pilón", "Río Cauto", "Yara"],
            "Santiago de Cuba": ["Contramaestre", "Guamá", "Mella", "Palma Soriano", "San Luis", "Santiago de Cuba", "Segundo Frente", "Songo - La Maya", "Tercer Frente"],
            "Guantánamo": ["Baracoa", "Caimanera", "El Salvador", "Guantánamo", "Imías", "Maisí", "Manuel Tames", "Niceto Pérez", "San Antonio del Sur", "Yateras"],
            "Isla de la Juventud": ["Nueva Gerona", "La Demajagua", "Santa Fe"]
        };

        const provSelect = document.getElementById("reg-province");
        Object.keys(PROVINCIAS_MUNICIPIOS).forEach(prov => {
            const opt = document.createElement("option");
            opt.value = prov; opt.textContent = prov; provSelect.appendChild(opt);
        });

        function loadMunicipalities() {
            const prov = provSelect.value;
            const munSelect = document.getElementById("reg-municipality");
            munSelect.innerHTML = "";
            if (!prov || !PROVINCIAS_MUNICIPIOS[prov]) {
                munSelect.innerHTML = '<option value="">Primero elige provincia...</option>'; return;
            }
            PROVINCIAS_MUNICIPIOS[prov].forEach(mun => {
                const opt = document.createElement("option");
                opt.value = mun; opt.textContent = mun; munSelect.appendChild(opt);
            });
        }

        function togglePassword(inputId, btn) {
            const inp = document.getElementById(inputId);
            if (inp.type === "password") { inp.type = "text"; btn.innerHTML = EYE_CLOSED_SVG; }
            else { inp.type = "password"; btn.innerHTML = EYE_OPEN_SVG; }
        }
        function toggleAuth(showRegister) {
            document.getElementById("login-form-box").style.display = showRegister ? "none" : "block";
            document.getElementById("register-form-box").style.display = showRegister ? "block" : "none";
        }

        async function doLogin() {
            const res = await fetch("/api/login", {
                method: "POST", headers: {"Content-Type": "application/json"}, credentials: "same-origin",
                body: JSON.stringify({ identifier: document.getElementById("login-id").value, password: document.getElementById("login-pass").value })
            });
            const data = await res.json();
            if (data.ok) { playRealtimeSound("login"); enterApp(); }
            else document.getElementById("login-err").innerText = data.error;
        }

        async function doRegister() {
            const payload = {
                full_name: document.getElementById("reg-name").value,
                username: document.getElementById("reg-user").value,
                email: document.getElementById("reg-email").value,
                password: document.getElementById("reg-pass").value,
                gender: document.getElementById("reg-gender").value,
                age: document.getElementById("reg-age").value,
                province: document.getElementById("reg-province").value,
                municipality: document.getElementById("reg-municipality").value
            };
            const res = await fetch("/api/register", {
                method: "POST", headers: {"Content-Type": "application/json"}, credentials: "same-origin", body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (data.ok) { playRealtimeSound("login"); enterApp(); }
            else document.getElementById("reg-err").innerText = data.error;
        }

        async function doLogout() {
            if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
            await fetch("/api/logout", {method: "POST", credentials: "same-origin"});
            location.reload();
        }

        let currentState = null, currentUser = null, pendingPostThumb = "", pendingPostFit = "fit", pendingChatThumb = "", activeChatUserId = null, lastMsgCount = 0, pollTimer = null;
        let lastProfileSyncedId = null, activeSharePost = null, pendingShareText = "", lastRenderedChatMsgs = [];
        let deletedConvPeerIds = new Set(), activeProfileUserId = null, activeProfileTab = "posts";
        let pendingStoryPhoto = "", pendingStoryFit = "fit", activeStoryId = null, viewedPostIds = new Set();

        const fabWrap = document.getElementById("techdev-fab-wrap");
        const robotBtn = document.getElementById("techdev-robot-btn");
        const restoreChip = document.getElementById("techdev-restore-chip");
        const techdevWin = document.getElementById("techdev-chat-window");

        let isHoldingBot = false, isDraggingBot = false, holdTimer = null;
        let dragOffsetX = 0, dragOffsetY = 0, startPointerX = 0, startPointerY = 0;

        function initTechDevBotState() {
            fabWrap.classList.add("active-user");
            const hiddenPref = localStorage.getItem("busco_techdev_hidden") === "1";
            if (hiddenPref) {
                fabWrap.classList.add("hidden-bot");
                restoreChip.classList.add("show");
            } else {
                fabWrap.classList.remove("hidden-bot");
                restoreChip.classList.remove("show");
            }
            const savedPos = JSON.parse(localStorage.getItem("busco_techdev_pos") || "null");
            if (savedPos && typeof savedPos.left === "number" && typeof savedPos.top === "number") {
                applyBotPosition(savedPos.left, savedPos.top);
            }
        }

        function applyBotPosition(left, top) {
            const w = fabWrap.offsetWidth || 72;
            const h = fabWrap.offsetHeight || 46;
            const maxLeft = Math.max(8, window.innerWidth - w - 8);
            const maxTop = Math.max(54, window.innerHeight - h - 76);
            fabWrap.style.left = Math.min(Math.max(8, left), maxLeft) + "px";
            fabWrap.style.top = Math.min(Math.max(54, top), maxTop) + "px";
            fabWrap.style.right = "auto";
            fabWrap.style.bottom = "auto";
        }

        function hideTechDevBot(e) {
            if (e) e.stopPropagation();
            closeTechDevChat();
            fabWrap.classList.add("hidden-bot");
            restoreChip.classList.add("show");
            localStorage.setItem("busco_techdev_hidden", "1");
        }

        function restoreTechDevBot() {
            fabWrap.classList.remove("hidden-bot");
            restoreChip.classList.remove("show");
            localStorage.setItem("busco_techdev_hidden", "0");
        }

        function toggleTechDevChat() {
            const willOpen = !techdevWin.classList.contains("open");
            if (willOpen) {
                techdevWin.classList.add("open");
                pushNavState("modal:techdev");
                document.getElementById("techdev-input").focus();
            } else {
                closeTechDevChat();
            }
        }

        function closeTechDevChat() { techdevWin.classList.remove("open"); }

        robotBtn.addEventListener("pointerdown", (e) => {
            if (e.button !== undefined && e.button !== 0 && e.pointerType === "mouse") return;
            startPointerX = e.clientX; startPointerY = e.clientY;
            const rect = fabWrap.getBoundingClientRect();
            dragOffsetX = e.clientX - rect.left; dragOffsetY = e.clientY - rect.top;
            isHoldingBot = false; isDraggingBot = false;
            clearTimeout(holdTimer);
            holdTimer = setTimeout(() => {
                isHoldingBot = true; isDraggingBot = true;
                robotBtn.classList.add("dragging"); applyBotPosition(rect.left, rect.top);
            }, 260);
        });

        window.addEventListener("pointermove", (e) => {
            if (!isDraggingBot) {
                const moved = Math.hypot(e.clientX - startPointerX, e.clientY - startPointerY);
                if (moved > 8 && holdTimer) {
                    clearTimeout(holdTimer); isDraggingBot = true;
                    robotBtn.classList.add("dragging");
                    const rect = fabWrap.getBoundingClientRect(); applyBotPosition(rect.left, rect.top);
                }
            }
            if (isDraggingBot) { e.preventDefault(); applyBotPosition(e.clientX - dragOffsetX, e.clientY - dragOffsetY); }
        }, { passive: false });

        window.addEventListener("pointerup", (e) => {
            clearTimeout(holdTimer); holdTimer = null;
            if (isDraggingBot) {
                const rect = fabWrap.getBoundingClientRect();
                localStorage.setItem("busco_techdev_pos", JSON.stringify({ left: rect.left, top: rect.top }));
                robotBtn.classList.remove("dragging"); isDraggingBot = false; isHoldingBot = false; return;
            }
            const moved = Math.hypot(e.clientX - startPointerX, e.clientY - startPointerY);
            if (!isHoldingBot && moved < 8 && e.target.closest("#techdev-robot-btn")) toggleTechDevChat();
            isHoldingBot = false;
        });

        document.addEventListener("pointerdown", (e) => {
            if (!techdevWin.classList.contains("open")) return;
            if (e.target.closest("#techdev-chat-window") || e.target.closest("#techdev-fab-wrap")) return;
            closeTechDevChat();
        });

        async function sendTechDevMessage() {
            const inp = document.getElementById("techdev-input");
            const btn = document.getElementById("techdev-send-btn");
            const msgsBox = document.getElementById("techdev-msgs");
            const text = inp.value.trim();
            if (!text) return;

            const userBubble = document.createElement("div");
            userBubble.className = "td-msg td-msg-user"; userBubble.textContent = text;
            msgsBox.appendChild(userBubble); inp.value = ""; msgsBox.scrollTop = msgsBox.scrollHeight;

            const loadingBubble = document.createElement("div");
            loadingBubble.className = "td-msg td-msg-bot"; loadingBubble.textContent = "TechDev está pensando...";
            msgsBox.appendChild(loadingBubble); msgsBox.scrollTop = msgsBox.scrollHeight;

            btn.disabled = true;
            try {
                const res = await fetch("/api/ai/assist", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({ prompt: text, mode: "chatbot" })
                });
                const data = await res.json();
                loadingBubble.textContent = data.ok && data.reply ? data.reply : (data.error || "No pude responder ahora mismo.");
            } catch (err) {
                loadingBubble.textContent = "Error de conexión con TechDev.";
            } finally {
                btn.disabled = false; msgsBox.scrollTop = msgsBox.scrollHeight;
            }
        }

        function enterApp() {
            const auth = document.getElementById("auth-screen");
            const app = document.getElementById("app-container");
            auth.classList.add("hidden"); auth.style.display = "none"; app.style.display = "block";
            initTechDevBotState();
            touchActivity(); refreshState();
            if (!pollTimer) pollTimer = setInterval(() => {
                if (Date.now() - lastActivityAt > 5 * 60 * 1000) {
                    alert("Tu sesión se cerró por inactividad (más de 5 minutos).");
                    doLogout(); return;
                }
                refreshState();
            }, 6000);
        }

        let lastActivityAt = Date.now();
        function touchActivity() { lastActivityAt = Date.now(); }
        ["click", "touchstart", "keydown", "scroll", "mousemove"].forEach(ev => {
            document.addEventListener(ev, touchActivity, { passive: true });
        });

        function setThemeMode(mode) {
            if (mode === "light") {
                document.body.classList.add("light-theme");
                document.getElementById("theme-light-btn").classList.add("active");
                document.getElementById("theme-dark-btn").classList.remove("active");
            } else {
                document.body.classList.remove("light-theme");
                document.getElementById("theme-dark-btn").classList.add("active");
                document.getElementById("theme-light-btn").classList.remove("active");
            }
        }

        async function refreshState() {
            const res = await fetch("/api/state", { credentials: "same-origin", cache: "no-store" });
            const data = await res.json();
            if (!data.logged_in) {
                if (data.force_reason && currentUser) { alert(data.force_reason); location.reload(); }
                return;
            }

            if (currentUser && currentUser.id !== data.me.id) {
                activeChatUserId = null; lastRenderedChatMsgs = []; deletedConvPeerIds.clear();
                lastProfileSyncedId = null; viewedPostIds.clear(); closeTopOverlayOrDrawer();
            }

            currentState = data; currentUser = data.me;
            const filteredIncoming = (data.incoming_messages || []).filter(m => !deletedConvPeerIds.has(m.sender_id));
            data.incoming_messages = filteredIncoming;

            const isAdmin = currentUser.role === "Administrador";
            document.getElementById("drawer-admin-link").style.display = isAdmin ? "flex" : "none";

            const seenReact = JSON.parse(localStorage.getItem("busco_seen_react") || "[]");
            const seenMsg = JSON.parse(localStorage.getItem("busco_seen_msg") || "[]");
            const reactIds = (data.received_reactions || []).map(r => r.id);
            const mentionUnread = (data.mention_notifs || []).filter(n => !n.is_read);
            const rCount = reactIds.filter(id => !seenReact.includes(id)).length + mentionUnread.length;
            const msgIds = filteredIncoming.map(m => m.id);
            const mCount = msgIds.filter(id => !seenMsg.includes(id)).length;
            const bReact = document.getElementById("bubble-reactions");
            const bMsg = document.getElementById("bubble-messages");
            bReact.innerText = rCount; bReact.classList.toggle("show", rCount > 0);
            bMsg.innerText = mCount; bMsg.classList.toggle("show", mCount > 0);

            if (mCount > lastMsgCount && lastMsgCount > 0) playRealtimeSound("message");
            lastMsgCount = mCount;

            renderProfile(data.me);
            renderOnlineUsers(data.online_users);
            renderStories(data.stories);
            renderPosts(data.posts);
            renderSavedPosts(data.posts);
            renderOtherUsers(data.other_users);
            if (isAdmin) renderAdminPanel(data);
            if (activeChatUserId && document.getElementById("chat-modal").style.display === "flex") loadChatMessages();
            if (activeProfileUserId && document.getElementById("user-profile-modal").style.display === "flex") renderUserProfileContent(activeProfileUserId, activeProfileTab);
            if (activeStoryId && document.getElementById("view-story-modal").style.display === "flex") renderStoryViewer(activeStoryId);
        }

        function renderBadges(role) {
            if (role === "Administrador") return ADMIN_BADGES_SVG;
            if (role === "Colaborador") return COLLAB_BADGE_SVG;
            return "";
        }

        function renderRoleTag(role) {
            if (role === "Administrador") return `<div class="role-pill role-admin" style="display:inline-flex;align-items:center;gap:4px;"><span class="role-anim-label role-admin-label">Administrador</span><span class="ico-svg" style="width:16px;height:16px;">${ICON_BLUE_VERIFIED}</span><span class="ico-svg crown-real" style="width:20px;height:17px;">${ICON_GOLD_CROWN}</span></div>`;
            if (role === "Colaborador") return `<div class="role-pill role-collab" style="display:inline-flex;align-items:center;gap:4px;"><span class="role-anim-label role-collab-label">Colaborador</span><span class="ico-svg" style="width:16px;height:16px;">${ICON_GOLD_VERIFIED}</span></div>`;
            return `<div class="role-pill role-user">Usuario</div>`;
        }

        function renderProfile(me) {
            document.getElementById("profileFullName").innerText = me.full_name;
            document.getElementById("profileBadges").innerHTML = renderBadges(me.role);
            document.getElementById("profileUsername").innerText = "@" + me.username;
            document.getElementById("profileRoleBadge").innerHTML = renderRoleTag(me.role);
            document.getElementById("profileLocation").innerText = `${me.province}, ${me.municipality} • ${me.age} años`;
            document.getElementById("info-user-val").innerText = "@" + me.username;
            document.getElementById("info-email-val").innerText = me.email;
            document.getElementById("info-joined-val").innerText = me.joined_at || "28 nov. 2026";

            const av = document.getElementById("profileAvatarDisplay");
            if (me.avatar) av.innerHTML = `<img src="${me.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">`;
            else av.innerText = me.full_name.charAt(0).toUpperCase();

            const cov = document.getElementById("profileCoverImg");
            if (me.cover) { cov.src = me.cover; cov.style.display = "block"; }

            const ep = document.getElementById("edit-province");
            if (ep && Object.keys(PROVINCIAS_MUNICIPIOS || {}).length) {
                if (!ep.options.length || ep.options.length < 2) {
                    ep.innerHTML = `<option value="">Provincia</option>` + Object.keys(PROVINCIAS_MUNICIPIOS).map(p => `<option value="${p}">${p}</option>`).join("");
                }
                if (lastProfileSyncedId !== me.id) {
                    lastProfileSyncedId = me.id;
                    document.getElementById("edit-username").value = me.username;
                    document.getElementById("edit-age").value = me.age || "";
                    ep.value = me.province || "";
                    loadEditMunicipalities(me.municipality || "");
                }
            }
        }

        function loadEditMunicipalities(preferredMun = "") {
            const prov = document.getElementById("edit-province").value;
            const em = document.getElementById("edit-municipality");
            if (!em) return;
            em.innerHTML = `<option value="">Municipio</option>`;
            if (prov && PROVINCIAS_MUNICIPIOS[prov]) {
                PROVINCIAS_MUNICIPIOS[prov].forEach(mun => {
                    const o = document.createElement("option");
                    o.value = mun; o.textContent = mun; em.appendChild(o);
                });
                if (preferredMun && PROVINCIAS_MUNICIPIOS[prov].includes(preferredMun)) em.value = preferredMun;
                else if (PROVINCIAS_MUNICIPIOS[prov].length > 0) em.value = PROVINCIAS_MUNICIPIOS[prov][0];
            }
        }

        async function saveUsernameOnly() {
            const res = await fetch("/api/profile/update", {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ username: document.getElementById("edit-username").value })
            });
            const data = await res.json();
            if (!data.ok) return alert(data.error);
            lastProfileSyncedId = null; alert("Usuario actualizado."); refreshState();
        }

        async function saveProfileDetails() {
            const payload = {
                age: document.getElementById("edit-age").value,
                province: document.getElementById("edit-province").value,
                municipality: document.getElementById("edit-municipality").value
            };
            if (!payload.province || !payload.municipality) return alert("Selecciona provincia y municipio.");
            const res = await fetch("/api/profile/update", {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (!data.ok) return alert(data.error || "Error al guardar");
            lastProfileSyncedId = null; alert("Datos actualizados."); refreshState();
        }

        function renderOnlineUsers(users) {
            const strip = document.getElementById("onlineStrip");
            strip.innerHTML = users.length ? users.map(u => `
                <div class="online-user-pill" onclick="openUserProfile(${u.id})" title="${u.full_name}">
                    <div class="avatar-wrap">
                        <div class="avatar-img">${u.avatar ? `<img src="${u.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : u.full_name.charAt(0)}</div>
                        <span class="online-dot"></span>
                    </div>
                    <span style="font-size:0.68rem; color:var(--text-muted); margin-top:4px; max-width:58px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">@${u.username}</span>
                </div>
            `).join("") : `<div style="font-size:0.74rem; color:var(--text-muted); padding:4px 0;">Nadie más en línea ahora</div>`;
        }

        // ================= ESTADOS (AJUSTE A PANTALLA + REACCIONES FB + QUIÉN VIO) =================
        function setStoryFitMode(mode) {
            pendingStoryFit = mode;
            const img = document.getElementById("story-photo-preview");
            img.classList.toggle("fit-contain", mode === "fit");
            img.classList.toggle("fit-cover", mode === "cover");
            document.getElementById("story-fit-screen-btn").style.borderColor = mode === "fit" ? "#ffd700" : "";
            document.getElementById("story-fit-screen-btn").style.color = mode === "fit" ? "#ffd700" : "";
            document.getElementById("story-fit-fill-btn").style.borderColor = mode === "cover" ? "#ffd700" : "";
            document.getElementById("story-fit-fill-btn").style.color = mode === "cover" ? "#ffd700" : "";
        }

        function renderStories(stories) {
            const row = document.getElementById("storiesRow");
            const myAv = currentUser && currentUser.avatar
                ? `<img src="${currentUser.avatar}">`
                : `<span>${(currentUser && currentUser.full_name ? currentUser.full_name : "U").charAt(0)}</span>`;

            const myStory = (stories || []).find(s => s.user_id === currentUser.id);
            const myItemHtml = `
                <div class="story-circle-item" onclick="${myStory ? `openStoryViewer(${myStory.id})` : 'openCreateStoryModal()'}">
                    ${myStory ? `<button type="button" class="story-delete-btn" onclick="deleteStory(event, ${myStory.id})" title="Eliminar estado"><span class="ico-svg" style="width:11px;height:11px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 6L18 18M18 6L6 18" stroke="#fff" stroke-width="2.6" stroke-linecap="round"/></svg></span></button>` : ""}
                    <div class="story-ring-wrap ${myStory ? '' : 'mine-ring'}">
                        <div class="story-ring-inner">${myStory && myStory.image_data ? `<img src="${myStory.image_data}" class="${myStory.image_fit === 'cover' ? 'fit-cover' : 'fit-contain'}">` : myAv}</div>
                    </div>
                    <button type="button" class="story-plus-badge" onclick="event.stopPropagation(); openCreateStoryModal();" title="Agregar estado">
                        <span class="ico-svg" style="width:13px;height:13px;">${SVG_PLUS_REAL}</span>
                    </button>
                    <span class="story-label">Mi estado</span>
                </div>`;

            const othersHtml = (stories || []).filter(s => s.user_id !== currentUser.id).map(s => {
                const inner = s.image_data
                    ? `<img src="${s.image_data}" class="${s.image_fit === 'cover' ? 'fit-cover' : 'fit-contain'}">`
                    : (s.avatar ? `<img src="${s.avatar}">` : `<span>${(s.text_content || s.username).slice(0, 6)}</span>`);
                return `
                <div class="story-circle-item" onclick="openStoryViewer(${s.id})" title="${(s.text_content || s.username).replace(/"/g, "")}">
                    <div class="story-ring-wrap">
                        <div class="story-ring-inner">${inner}</div>
                    </div>
                    <div class="story-sub-badge">
                        <span class="ico-svg" style="width:12px;height:12px;"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="8" r="4" fill="#111827"/><path d="M4.5 19.5C4.5 16.2 7.8 14 12 14C16.2 14 19.5 16.2 19.5 19.5" stroke="#111827" stroke-width="2.2" stroke-linecap="round"/></svg></span>
                    </div>
                    <span class="story-label">@${s.username}</span>
                </div>`;
            }).join("");

            row.innerHTML = myItemHtml + othersHtml;
        }

        function openCreateStoryModal() {
            pendingStoryPhoto = "";
            setStoryFitMode("fit");
            document.getElementById("story-text-input").value = "";
            document.getElementById("story-photo-input").value = "";
            document.getElementById("story-photo-box").style.display = "none";
            document.getElementById("story-fit-row").style.display = "none";
            document.getElementById("story-photo-status").innerText = "Sin foto";
            document.getElementById("create-story-modal").style.display = "flex";
            pushNavState("modal:create-story");
        }

        function handleStoryPhoto(e) {
            const file = e.target.files[0];
            if (!file) return;
            createThumbnailDataUrl(file, 640, 0.75, (thumb) => {
                pendingStoryPhoto = thumb;
                const prev = document.getElementById("story-photo-preview");
                prev.src = thumb;
                document.getElementById("story-photo-box").style.display = "block";
                document.getElementById("story-fit-row").style.display = "flex";
                document.getElementById("story-photo-status").innerText = "Foto lista";
            });
        }

        async function publishStory() {
            const txt = document.getElementById("story-text-input").value.trim();
            if (!txt && !pendingStoryPhoto) return alert("Escribe un texto o elige una foto para tu estado.");
            const res = await fetch("/api/stories", {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ text_content: txt, image_data: pendingStoryPhoto, image_fit: pendingStoryFit })
            });
            const data = await res.json();
            if (!data.ok) return alert(data.error || "No se pudo publicar el estado.");
            pendingStoryPhoto = "";
            goBackNav();
            refreshState();
        }

        async function openStoryViewer(storyId) {
            activeStoryId = storyId;
            document.getElementById("view-story-modal").style.display = "flex";
            pushNavState("modal:view-story");
            try { await fetch(`/api/stories/${storyId}/view`, { method: "POST" }); } catch (e) {}
            await refreshState();
            renderStoryViewer(storyId);
        }

        function renderStoryViewer(storyId) {
            const card = document.getElementById("story-viewer-card");
            const st = (currentState && currentState.stories || []).find(x => x.id === storyId);
            if (!st) {
                card.innerHTML = `<div style="padding:12px; text-align:center; color:var(--text-muted);">Este estado ya expiró o fue eliminado.</div>`;
                return;
            }
            const rx = st.reactions || {};
            const rxButtons = Object.keys(FB_REACTIONS).map(k => {
                const active = st.my_reaction === k;
                const cnt = rx[k] || 0;
                return `<button type="button" class="react-chip" style="${active ? 'border-color:#ffd700;background:rgba(212,175,55,0.22);' : ''}" onclick="reactToStory(${st.id}, '${k}')">
                    <span class="fb-react-emoji ${active ? 'fb-react-burst' : ''}">${FB_REACTIONS[k].svg}</span>
                    <span>${FB_REACTIONS[k].label}</span>
                    ${cnt ? `<b>${cnt}</b>` : ""}
                </button>`;
            }).join("");

            const totalRx = Object.values(rx).reduce((a, b) => a + b, 0);
            const viewers = st.viewers || [];
            const viewersHtml = viewers.length ? viewers.map(v => `
                <div class="story-viewer-row" onclick="goBackNav(); openUserProfile(${v.user_id});" style="cursor:pointer;">
                    <div style="display:flex; align-items:center; gap:9px; min-width:0;">
                        <div class="avatar-img" style="width:32px;height:32px;font-size:0.78rem;">${v.avatar ? `<img src="${v.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : (v.full_name || "U").charAt(0)}</div>
                        <div style="min-width:0;">
                            <div style="font-weight:700;font-size:0.82rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${v.full_name}</div>
                            <div style="font-size:0.7rem;color:#ffd700;">@${v.username}</div>
                        </div>
                    </div>
                    <span class="ico-svg" style="width:15px;height:15px;opacity:0.85;">${SVG_EYE_REAL}</span>
                </div>
            `).join("") : `<div style="font-size:0.78rem; color:var(--text-muted); padding:4px 2px;">Aún no hay visualizaciones de otros usuarios.</div>`;

            const storyImgFitClass = st.image_fit === "cover" ? "fit-cover" : "fit-contain";

            card.innerHTML = `
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; gap:8px;">
                    <div style="display:flex; align-items:center; gap:8px; min-width:0;">
                        <div class="avatar-img" style="width:36px;height:36px;font-size:0.85rem;">${st.avatar ? `<img src="${st.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : st.full_name.charAt(0)}</div>
                        <div style="min-width:0;">
                            <div style="font-weight:700; font-size:0.88rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${st.full_name}</div>
                            <div style="font-size:0.72rem; color:#ffd700; display:inline-flex; align-items:center; gap:4px;">
                                <span>@${st.username}</span>
                                <span class="ico-svg" style="width:13px;height:13px;">${SVG_CLOCK_24H}</span>
                                <span>24h</span>
                            </div>
                        </div>
                    </div>
                    <div style="display:flex; gap:6px; align-items:center;">
                        ${st.user_id === currentUser.id ? `<button type="button" class="gold-btn" style="border-color:#ef4444;color:#fca5a5;padding:5px 10px;font-size:0.72rem;" onclick="deleteStory(event, ${st.id})"><span class="ico-svg" style="width:13px;height:13px;">${SVG_TRASH_REAL}</span><span>Eliminar</span></button>` : ""}
                        <button type="button" class="circle-icon-btn" onclick="goBackNav()">
                            <span class="ico-svg" style="width:14px;height:14px;"><svg viewBox="0 0 24 24" fill="none"><path d="M6 6L18 18M18 6L6 18" stroke="#ff5e7e" stroke-width="2.4" stroke-linecap="round"/></svg></span>
                        </button>
                    </div>
                </div>
                ${st.image_data ? `<div class="media-preview-box" style="display:block;height:240px;"><img src="${st.image_data}" class="${storyImgFitClass}"></div>` : ""}
                ${st.text_content ? `<div style="padding:12px; background:var(--surface-soft); border-radius:14px; font-size:0.94rem; margin-bottom:10px;">${renderRealTokens(st.text_content)}</div>` : ""}
                <div class="story-stats-bar">
                    <span class="story-stat-item">
                        <span class="ico-svg" style="width:16px;height:16px;">${SVG_EYE_REAL}</span>
                        <span>${st.views_count || 0} vistas</span>
                    </span>
                    <span class="story-stat-item">
                        <span class="ico-svg" style="width:15px;height:15px;">${SVG_REACTION_COUNTER}</span>
                        <span>${totalRx} reacciones</span>
                    </span>
                </div>
                <div style="display:flex; flex-wrap:wrap; gap:6px;">${rxButtons}</div>
                <div class="story-viewers-box">
                    <div style="font-size:0.76rem; font-weight:700; color:#ffd700; margin-bottom:7px; display:flex; align-items:center; gap:6px;">
                        <span class="ico-svg" style="width:15px;height:15px;">${SVG_EYE_REAL}</span>
                        <span>Visto por (${viewers.length})</span>
                    </div>
                    <div style="max-height:145px; overflow-y:auto;">${viewersHtml}</div>
                </div>
            `;
        }

        async function reactToStory(storyId, reaction) {
            await fetch(`/api/stories/${storyId}/react`, {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ reaction })
            });
            refreshState();
        }

        async function deleteStory(e, id) {
            if (e) e.stopPropagation();
            await fetch(`/api/stories/${id}`, { method: "DELETE" });
            if (activeStoryId === id) {
                activeStoryId = null;
                goBackNav();
            }
            refreshState();
        }

        // ================= POSTS + AJUSTE FOTO + REACCIONES FB + QUIÉN VIO =================
        function setPostFitMode(mode) {
            pendingPostFit = mode;
            const img = document.getElementById("post-photo-preview");
            img.classList.toggle("fit-contain", mode === "fit");
            img.classList.toggle("fit-cover", mode === "cover");
            document.getElementById("post-fit-screen-btn").style.borderColor = mode === "fit" ? "#ffd700" : "";
            document.getElementById("post-fit-screen-btn").style.color = mode === "fit" ? "#ffd700" : "";
            document.getElementById("post-fit-fill-btn").style.borderColor = mode === "cover" ? "#ffd700" : "";
            document.getElementById("post-fit-fill-btn").style.color = mode === "cover" ? "#ffd700" : "";
        }

        function handlePostPhoto(e) {
            const file = e.target.files[0];
            if (!file) return;
            createThumbnailDataUrl(file, 640, 0.72, (thumb) => {
                pendingPostThumb = thumb;
                const prev = document.getElementById("post-photo-preview");
                prev.src = thumb;
                document.getElementById("post-photo-box").style.display = "block";
                document.getElementById("post-fit-row").style.display = "flex";
                document.getElementById("post-photo-status").innerText = "Miniatura lista";
            });
        }

        async function assistPostWithAI() {
            const textarea = document.getElementById("post-content");
            const btn = document.getElementById("ai-assist-btn");
            const prompt = textarea.value.trim();
            if (!prompt) return alert("Escribe primero una idea o borrador en el cuadro.");
            btn.disabled = true; const prevLabel = btn.innerText; btn.innerText = "Pensando...";
            try {
                const res = await fetch("/api/ai/assist", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({ prompt, mode: "post" })
                });
                const data = await res.json();
                if (data.ok && data.reply) textarea.value = data.reply;
                else alert(data.error || "No se pudo obtener respuesta de la IA.");
            } catch (e) { alert("Error de conexión con la IA."); }
            finally { btn.disabled = false; btn.innerText = prevLabel; }
        }

        async function assistChatWithAI() {
            const input = document.getElementById("chat-input");
            const btn = document.getElementById("ai-chat-btn");
            let prompt = input.value.trim();
            if (!prompt && lastRenderedChatMsgs.length) {
                const lastMsg = lastRenderedChatMsgs[lastRenderedChatMsgs.length - 1];
                prompt = `Sugiere una respuesta breve y amigable para este mensaje en el chat: "${lastMsg.body || "Hola"}"`;
            }
            if (!prompt) return alert("Escribe algo o ten algún mensaje en el chat para pedir sugerencias a la IA.");
            btn.disabled = true; const prevLabel = btn.innerText; btn.innerText = "...";
            try {
                const res = await fetch("/api/ai/assist", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({ prompt, mode: "chat" })
                });
                const data = await res.json();
                if (data.ok && data.reply) { input.value = data.reply; input.focus(); }
                else alert(data.error || "No se pudo obtener respuesta de la IA.");
            } catch (e) { alert("Error de conexión con la IA."); }
            finally { btn.disabled = false; btn.innerText = prevLabel; }
        }

        async function assistSearchWithAI() {
            const inp = document.getElementById("search-query");
            const btn = document.getElementById("ai-search-btn");
            const q = inp.value.trim();
            if (!q) return alert("Escribe una consulta o tema en el buscador para que la IA lo refine.");
            btn.disabled = true; const prevLabel = btn.innerText; btn.innerText = "...";
            try {
                const res = await fetch("/api/ai/assist", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({ prompt: q, mode: "search" })
                });
                const data = await res.json();
                if (data.ok && data.reply) { inp.value = data.reply.replace(/^["']|["']$/g, "").trim(); runSearchFilter(); }
                else alert(data.error || "No se pudo consultar la IA.");
            } catch (e) { alert("Error de conexión con la IA."); }
            finally { btn.disabled = false; btn.innerText = prevLabel; }
        }

        async function publishPost() {
            const content = document.getElementById("post-content").value.trim();
            if (!content && !pendingPostThumb) return alert("Escribe algo o adjunta una foto.");
            const res = await fetch("/api/posts", {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ content, image_thumb: pendingPostThumb, image_fit: pendingPostFit })
            });
            const data = await res.json();
            if (!data.ok) return alert(data.error || "Error al publicar");
            document.getElementById("post-content").value = "";
            document.getElementById("post-photo-input").value = "";
            document.getElementById("post-photo-box").style.display = "none";
            document.getElementById("post-fit-row").style.display = "none";
            document.getElementById("post-photo-status").innerText = "Sin foto";
            pendingPostThumb = ""; setPostFitMode("fit"); refreshState();
        }

        async function registerPostView(postId) {
            if (viewedPostIds.has(postId)) return;
            viewedPostIds.add(postId);
            try {
                const res = await fetch(`/api/posts/${postId}/view`, { method: "POST" });
                const data = await res.json();
                if (data.ok) {
                    const el = document.getElementById(`post-views-${postId}`);
                    if (el) el.innerText = data.views_count;
                }
            } catch (e) {}
        }

        let postViewObserver = null;
        function observeVisiblePosts() {
            if (!("IntersectionObserver" in window)) {
                document.querySelectorAll("[data-post-view-id]").forEach(el => registerPostView(Number(el.dataset.postViewId)));
                return;
            }
            if (!postViewObserver) {
                postViewObserver = new IntersectionObserver((entries) => {
                    entries.forEach(entry => {
                        if (entry.isIntersecting) {
                            const pid = Number(entry.target.dataset.postViewId);
                            if (pid) registerPostView(pid);
                        }
                    });
                }, { threshold: 0.35 });
            }
            document.querySelectorAll("[data-post-view-id]").forEach(el => postViewObserver.observe(el));
        }

        function openPostViewersModal(postId) {
            const p = (currentState && currentState.posts || []).find(x => x.id === postId);
            if (!p) return;
            const viewers = p.viewers || [];
            const titleEl = document.getElementById("tray-title");
            const bodyEl = document.getElementById("tray-body");
            titleEl.innerText = `Vistas (${viewers.length})`;
            bodyEl.innerHTML = viewers.length ? viewers.map(v => `
                <div class="story-viewer-row" onclick="goBackNav(); openUserProfile(${v.user_id});" style="cursor:pointer;">
                    <div style="display:flex; align-items:center; gap:9px; min-width:0;">
                        <div class="avatar-img" style="width:34px;height:34px;font-size:0.8rem;">${v.avatar ? `<img src="${v.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : (v.full_name || "U").charAt(0)}</div>
                        <div style="min-width:0;">
                            <div style="font-weight:700;font-size:0.84rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${v.full_name}</div>
                            <div style="font-size:0.72rem;color:#ffd700;">@${v.username}</div>
                        </div>
                    </div>
                    <span class="ico-svg" style="width:15px;height:15px;">${SVG_EYE_REAL}</span>
                </div>
            `).join("") : `<div style="font-size:0.8rem; color:var(--text-muted);">Aún no hay visualizaciones registradas en esta publicación.</div>`;
            document.getElementById("tray-modal").style.display = "flex";
            pushNavState("modal:tray");
        }

        async function reactPost(postId, reaction, btnEl) {
            if (btnEl) {
                const ico = btnEl.querySelector(".fb-react-emoji");
                if (ico) { ico.classList.remove("fb-react-burst"); void ico.offsetWidth; ico.classList.add("fb-react-burst"); }
            }
            await fetch(`/api/posts/${postId}/react`, {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({reaction})
            });
            setTimeout(refreshState, 220);
        }

        async function toggleSavePost(postId) {
            await fetch(`/api/posts/${postId}/save`, { method: "POST" });
            refreshState();
        }

        async function reportPostToAdmin(postId) {
            const reason = prompt("¿Cuál es el motivo del reporte para el administrador?", "Contenido inapropiado");
            if (!reason) return;
            await fetch(`/api/posts/${postId}/report`, {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({reason})
            });
            alert("Reporte enviado al Panel Administrativo.");
        }

        function getPostShareUrl(post) {
            const base = window.location.origin || "http://127.0.0.1:5000";
            return `${base}/#post-${post.id}`;
        }

        function openShareSheet(post) {
            activeSharePost = post;
            document.getElementById("share-sheet-backdrop").classList.add("open");
            pushNavState("modal:share");
        }
        function closeShareSheet() { document.getElementById("share-sheet-backdrop").classList.remove("open"); }

        async function shareSheetRepost() {
            if (!activeSharePost) return;
            const pid = activeSharePost.id;
            closeShareSheet();
            const res = await fetch(`/api/posts/${pid}/repost`, { method: "POST" });
            const data = await res.json();
            if (data.ok) { alert("Repostado en tu perfil."); refreshState(); }
        }

        async function shareSheetNative() {
            if (!activeSharePost) return;
            const url = getPostShareUrl(activeSharePost);
            const title = `Publicación de @${activeSharePost.username}`;
            const text = activeSharePost.content || title;
            closeShareSheet();
            if (navigator.share) {
                try { await navigator.share({ title, text, url }); return; }
                catch (err) { if (err && err.name === "AbortError") return; }
            }
            shareSheetCopyLinkFromUrl(url);
        }

        function shareSheetCopyLinkFromUrl(url) {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(url).then(() => alert("Enlace copiado al portapapeles."))
                    .catch(() => prompt("Copia el enlace:", url));
            } else { prompt("Copia el enlace:", url); }
        }

        function shareSheetCopyLink() {
            if (!activeSharePost) return;
            const url = getPostShareUrl(activeSharePost);
            closeShareSheet(); shareSheetCopyLinkFromUrl(url);
        }

        function shareSheetSendMessage() {
            if (!activeSharePost || !currentState) return;
            const url = getPostShareUrl(activeSharePost);
            const preview = (activeSharePost.content || "").trim();
            pendingShareText = preview ? `${preview.slice(0, 120)} — ${url}` : `Publicación de @${activeSharePost.username}: ${url}`;
            closeShareSheet();

            const titleEl = document.getElementById("tray-title");
            const bodyEl = document.getElementById("tray-body");
            titleEl.innerText = "Enviar por Mensaje";
            const users = currentState.other_users || [];
            bodyEl.innerHTML = users.length ? users.map(u => `
                <div class="comment-item" style="display:flex; justify-content:space-between; align-items:center; gap:8px; cursor:pointer;" onclick="sendSharedPostToUser(${u.id}, '${(u.full_name || "").replace(/'/g, "")}')">
                    <div style="display:flex; align-items:center; gap:10px; min-width:0;">
                        <div class="avatar-img" style="width:36px;height:36px;font-size:0.85rem;">${u.avatar ? `<img src="${u.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : (u.full_name || "?").charAt(0)}</div>
                        <div style="min-width:0;">
                            <div style="font-weight:700; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${u.full_name}</div>
                            <div style="font-size:0.74rem; color:#ffd700;">@${u.username}</div>
                        </div>
                    </div>
                    <span class="gold-btn" style="padding:5px 10px; font-size:0.72rem;">Enviar</span>
                </div>
            `).join("") : `<div style="font-size:0.8rem; color:var(--text-muted);">No hay otros usuarios disponibles.</div>`;
            document.getElementById("tray-modal").style.display = "flex";
            pushNavState("modal:tray");
        }

        async function sendSharedPostToUser(targetUserId, targetName) {
            const textToSend = pendingShareText; pendingShareText = ""; goBackNav();
            if (!textToSend) return;
            await fetch(`/api/chat/${targetUserId}/open`, { method: "POST" });
            await fetch(`/api/chat/${targetUserId}`, {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ body: textToSend, image_thumb: "" })
            });
            playRealtimeSound("message"); openChat(targetUserId, targetName);
        }

        function setReplyTarget(postId, commentId, username) {
            const inp = document.getElementById(`comment-input-${postId}`);
            inp.dataset.parentId = commentId; inp.placeholder = `Respondiendo a @${username}...`; inp.focus();
        }

        async function sendComment(postId) {
            const inp = document.getElementById(`comment-input-${postId}`);
            const body = inp.value.trim();
            const parentId = inp.dataset.parentId ? Number(inp.dataset.parentId) : null;
            if (!body) return;
            await fetch(`/api/posts/${postId}/comment`, {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ body, parent_id: parentId })
            });
            inp.value = ""; inp.dataset.parentId = ""; inp.placeholder = "Escribe un comentario...";
            refreshState();
        }

        function buildPostCardHtml(p) {
            const rxMap = p.reactions || {};
            const totalRx = Object.values(rxMap).reduce((a, b) => a + b, 0);
            const commentCnt = (p.comments || []).length;
            const viewsCnt = p.views_count || 0;
            const activeRxKey = p.my_reaction && FB_REACTIONS[p.my_reaction] ? p.my_reaction : "like";
            const hasReacted = Boolean(p.my_reaction && FB_REACTIONS[p.my_reaction]);
            const sharePayload = JSON.stringify({id: p.id, username: p.username, content: p.content || "", image_thumb: p.image_thumb || ""}).replace(/'/g, "&#39;");

            const topRxIcons = Object.keys(FB_REACTIONS).filter(k => (rxMap[k] || 0) > 0).slice(0, 3).map(k => `
                <span class="fb-react-emoji" style="width:16px;height:16px;margin-left:-3px;">${FB_REACTIONS[k].svg}</span>
            `).join("");

            const commentsHtml = (p.comments || []).map(c => `
                <div class="comment-item ${c.parent_id ? 'comment-reply' : ''}">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span style="font-weight:700; color:#ffd700;">@${c.username}</span>
                        <button type="button" style="background:none; border:none; color:#38bdf8; font-size:0.74rem; font-weight:600; cursor:pointer;" onclick="setReplyTarget(${p.id}, ${c.id}, '${c.username}')">Responder</button>
                    </div>
                    <div style="margin-top:3px;">${renderRealTokens(c.body)}</div>
                </div>
            `).join("");

            const icoComment = `<svg viewBox="0 0 24 24" fill="none"><path d="M4 5.5C4 4.1 5.1 3 6.5 3H17.5C18.9 3 20 4.1 20 5.5V14.5C20 15.9 18.9 17 17.5 17H9.2L5.2 20.5C4.6 21 3.7 20.6 3.7 19.8V5.5Z" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" fill="none"/></svg>`;
            const icoShare = `<svg viewBox="0 0 24 24" fill="none"><path d="M22 2L11 13" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/><path d="M22 2L15 22L11 13L2 9L22 2Z" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" fill="none"/></svg>`;
            const icoEye = `<svg viewBox="0 0 24 24" fill="none"><path d="M2.5 12C4.6 7.8 8 5.5 12 5.5C16 5.5 19.4 7.8 21.5 12C19.4 16.2 16 18.5 12 18.5C8 18.5 4.6 16.2 2.5 12Z" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="2.8" stroke="currentColor" stroke-width="1.8"/></svg>`;
            const postImgFitClass = p.image_fit === "cover" ? "fit-cover" : "fit-contain";

            return `
            <div class="card-box" id="post-${p.id}" data-post-view-id="${p.id}">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; gap:6px;">
                    <div style="display:flex; align-items:center; gap:10px; min-width:0; cursor:pointer;" onclick="openUserProfile(${p.user_id})">
                        <div class="avatar-wrap" style="width:40px; height:40px; flex-shrink:0;">
                            <div class="avatar-img">${p.avatar ? `<img src="${p.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : p.full_name.charAt(0)}</div>
                            ${p.is_online ? `<span class="online-dot" style="width:10px;height:10px;"></span>` : ""}
                        </div>
                        <div style="min-width:0;">
                            <div style="font-weight:700; font-size:0.88rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${p.full_name}${renderBadges(p.role)}</div>
                            <div style="font-size:0.74rem; color:#ffd700;">@${p.username}${p.shared_from ? ` • Reposteó de ${p.shared_from}` : ""}</div>
                        </div>
                    </div>
                    <div class="post-options-wrap">
                        <button type="button" class="gear-btn" id="gear-${p.id}" onclick="togglePostOptions(event, ${p.id})" title="Opciones">⚙️</button>
                        <div class="post-options-menu" id="opts-${p.id}">
                            <button type="button" class="post-opt-item" onclick="closePostOptions(${p.id}); toggleSavePost(${p.id});">
                                <span>${p.is_saved ? "Quitar de guardados" : "Guardar publicación"}</span>
                            </button>
                            <button type="button" class="post-opt-item danger" onclick="closePostOptions(${p.id}); reportPostToAdmin(${p.id});">
                                <span>Reportar al administrador</span>
                            </button>
                        </div>
                    </div>
                </div>

                ${p.content ? `<div style="font-size:0.9rem; line-height:1.45; margin-bottom:6px;">${renderRealTokens(p.content)}</div>` : ""}
                ${p.image_thumb ? `<div class="media-preview-box" style="display:block; height:210px;"><img src="${p.image_thumb}" class="${postImgFitClass}"></div>` : ""}

                <div style="display:flex; align-items:center; justify-content:space-between; margin-top:8px; font-size:0.74rem; color:var(--text-muted);">
                    <div style="display:inline-flex; align-items:center; gap:5px;">
                        ${topRxIcons ? `<span style="display:inline-flex;align-items:center;padding-left:3px;">${topRxIcons}</span>` : ""}
                        <span>${totalRx} reacciones</span>
                    </div>
                    <button type="button" onclick="openPostViewersModal(${p.id})" style="background:none;border:none;color:#7dd3fc;font-size:0.74rem;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:4px;">
                        <span class="ico-svg" style="width:14px;height:14px;">${icoEye}</span>
                        <span id="post-views-${p.id}">${viewsCnt}</span>
                        <span>vistas</span>
                    </button>
                </div>

                <div class="action-bar">
                    <button type="button" data-rx-trigger="1" class="action-btn ${hasReacted ? 'liked' : ''}"
                        style="${hasReacted ? `color:${FB_REACTIONS[activeRxKey].color};font-weight:700;` : ''}"
                        onclick="openReactionPicker(this, 'post', ${p.id})"
                        title="Elegir reacción animada">
                        <span class="fb-react-emoji ${hasReacted ? 'fb-react-burst' : ''}">${FB_REACTIONS[activeRxKey].svg}</span>
                        <span>${hasReacted ? FB_REACTIONS[activeRxKey].label : "Reaccionar"}</span>
                    </button>
                    <button type="button" class="action-btn" onclick="focusCommentInput(${p.id})" title="Comentar">
                        <span class="act-ico">${icoComment}</span>
                        <span class="action-count">${commentCnt}</span>
                    </button>
                    <button type="button" class="action-btn" onclick='openShareSheet(${sharePayload})' title="Compartir">
                        <span class="act-ico">${icoShare}</span>
                    </button>
                </div>

                <div class="comments-panel">
                    ${commentsHtml}
                    <div style="display:flex; gap:6px; margin-top:6px;">
                        <input type="text" id="comment-input-${p.id}" class="pill-input no-left" style="padding:8px 12px; font-size:0.8rem;" placeholder="Escribe un comentario...">
                        <button type="button" class="gold-btn" style="padding:6px 11px;" onclick="sendComment(${p.id})">Enviar</button>
                    </div>
                </div>
            </div>`;
        }

        function renderPosts(posts) {
            const list = document.getElementById("postsList");
            if (!posts.length) {
                list.innerHTML = `<div class="card-box" style="text-align:center; color:var(--text-muted);">No hay publicaciones todavía.</div>`;
                return;
            }
            list.innerHTML = posts.map(buildPostCardHtml).join("");
            observeVisiblePosts();
        }

        function renderSavedPosts(posts) {
            const list = document.getElementById("savedPostsList");
            const saved = posts.filter(p => p.is_saved);
            if (!saved.length) {
                list.innerHTML = `<div class="card-box" style="text-align:center; color:var(--text-muted);">Aún no has guardado publicaciones.</div>`;
                return;
            }
            list.innerHTML = saved.map(buildPostCardHtml).join("");
            observeVisiblePosts();
        }

        function togglePostOptions(e, postId) {
            e.stopPropagation();
            const menu = document.getElementById(`opts-${postId}`);
            const btn = document.getElementById(`gear-${postId}`);
            const wasOpen = menu && menu.classList.contains("show");
            document.querySelectorAll(".post-options-menu.show").forEach(m => m.classList.remove("show"));
            document.querySelectorAll(".gear-btn.open").forEach(b => b.classList.remove("open"));
            if (!wasOpen && menu) { menu.classList.add("show"); if (btn) btn.classList.add("open"); }
        }
        function closePostOptions(postId) {
            const menu = document.getElementById(`opts-${postId}`);
            const btn = document.getElementById(`gear-${postId}`);
            if (menu) menu.classList.remove("show");
            if (btn) btn.classList.remove("open");
        }
        document.addEventListener("click", () => {
            document.querySelectorAll(".post-options-menu.show").forEach(m => m.classList.remove("show"));
            document.querySelectorAll(".gear-btn.open").forEach(b => b.classList.remove("open"));
        });
        function focusCommentInput(postId) {
            const inp = document.getElementById(`comment-input-${postId}`);
            if (inp) { inp.scrollIntoView({behavior: "smooth", block: "center"}); inp.focus(); }
        }

        function renderOtherUsers(users) {
            const list = document.getElementById("usersList");
            if (!users.length) {
                list.innerHTML = `<div class="card-box" style="color:var(--text-muted); text-align:center;">No hay otros usuarios registrados aún.</div>`;
                return;
            }
            list.innerHTML = users.map(u => {
                let fBtn = `<button type="button" class="gold-btn" onclick="sendFriendReq(${u.id})">Agregar</button>`;
                if (u.friend_status === "sent") fBtn = `<button type="button" class="gold-btn" style="opacity:0.65;">Solicitado</button>`;
                else if (u.friend_status === "friends") fBtn = `<button type="button" class="gold-btn" style="border-color:#22c55e; color:#86efac;">Amigos</button>`;
                else if (u.friend_status === "incoming") fBtn = `<button type="button" class="gold-btn" style="border-color:#38bdf8; color:#7dd3fc;" onclick="acceptFriendReq(${u.request_id})">Aceptar</button>`;

                return `
                <div class="card-box" style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                    <div style="display:flex; align-items:center; gap:10px; min-width:0; cursor:pointer;" onclick="openUserProfile(${u.id})">
                        <div class="avatar-wrap" style="width:42px; height:42px; flex-shrink:0;">
                            <div class="avatar-img">${u.avatar ? `<img src="${u.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : u.full_name.charAt(0)}</div>
                            ${u.is_online ? `<span class="online-dot" style="width:10px;height:10px;"></span>` : ""}
                        </div>
                        <div style="min-width:0;">
                            <div style="font-weight:700; font-size:0.9rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${u.full_name}${renderBadges(u.role)}</div>
                            <div style="font-size:0.75rem; color:#ffd700;">@${u.username} • ${u.province}</div>
                        </div>
                    </div>
                    <div style="display:flex; gap:6px; flex-shrink:0;">
                        ${fBtn}
                        <button type="button" class="gold-btn" onclick="openChat(${u.id}, '${u.full_name.replace(/'/g, "")}')">Chat</button>
                    </div>
                </div>`;
            }).join("");
        }

        async function sendFriendReq(targetId) {
            await fetch("/api/friends/request", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({target_id: targetId}) });
            refreshState();
        }
        async function acceptFriendReq(requestId) {
            await fetch("/api/friends/accept", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({request_id: requestId}) });
            refreshState();
        }

        function openUserProfile(userId) {
            if (!currentState) return;
            if (currentUser && Number(userId) === Number(currentUser.id)) {
                const tabs = document.querySelectorAll(".nav-tab");
                switchTab("profile", tabs[2] || null); return;
            }
            activeProfileUserId = userId; activeProfileTab = "posts";
            renderUserProfileContent(userId, "posts");
            document.getElementById("user-profile-modal").style.display = "flex";
            pushNavState("modal:user-profile");
        }

        function switchUserProfileTab(tab) { activeProfileTab = tab; if (activeProfileUserId) renderUserProfileContent(activeProfileUserId, tab); }

        function renderUserProfileContent(userId, tab) {
            const u = (currentState.other_users || []).find(x => x.id === userId);
            const container = document.getElementById("user-profile-body");
            if (!u) { container.innerHTML = `<div class="card-box" style="padding:20px; text-align:center;">Usuario no encontrado.</div>`; return; }
            const isAdmin = currentUser && currentUser.role === "Administrador";
            const userPosts = (currentState.posts || []).filter(p => p.user_id === userId);
            const userReplies = (currentState.replies_by_user && currentState.replies_by_user[userId]) || [];
            const avatarHtml = u.avatar ? `<img src="${u.avatar}">` : (u.full_name || "?").charAt(0).toUpperCase();
            const coverHtml = u.cover ? `<img src="${u.cover}" class="up-cover">` : `<div class="up-cover"></div>`;
            let friendBtnHtml = `<button type="button" class="up-btn primary" onclick="sendFriendReq(${u.id})">Seguir</button>`;
            if (u.friend_status === "sent") friendBtnHtml = `<button type="button" class="up-btn">Solicitado</button>`;
            else if (u.friend_status === "friends") friendBtnHtml = `<button type="button" class="up-btn" style="border-color:#22c55e;color:#86efac;">Siguiendo</button>`;
            else if (u.friend_status === "incoming") friendBtnHtml = `<button type="button" class="up-btn primary" onclick="acceptFriendReq(${u.request_id})">Aceptar</button>`;

            const adminRoleControls = isAdmin ? `
                <div style="margin-top:10px; padding:10px; border-radius:12px; background:var(--surface-soft); display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
                    <span style="font-size:0.74rem; color:#ffd700; font-weight:700;">Rango:</span>
                    <button type="button" class="react-chip" onclick="setRole(${u.id}, 'Colaborador')">Colaborador</button>
                    <button type="button" class="react-chip" onclick="setRole(${u.id}, 'Usuario')">Quitar rango</button>
                </div>` : "";

            let tabContentHtml = "";
            if (tab === "posts") {
                tabContentHtml = userPosts.length ? userPosts.map(p => `
                    <div style="padding:12px 14px; border-bottom:1px solid rgba(255,255,255,0.07);">
                        <div style="font-size:0.88rem; margin-bottom:6px;">${renderRealTokens(p.content || "")}</div>
                        ${p.image_thumb ? `<div class="media-preview-box" style="display:block;height:165px;"><img src="${p.image_thumb}" class="${p.image_fit === 'cover' ? 'fit-cover' : 'fit-contain'}"></div>` : ""}
                        <div style="font-size:0.74rem; color:#9ca3af;">${p.views_count || 0} vistas • ${Object.values(p.reactions || {}).reduce((a, b) => a + b, 0)} reacciones</div>
                    </div>`).join("") : `<div style="padding:24px; text-align:center; color:#9ca3af; font-size:0.85rem;">Sin publicaciones aún.</div>`;
            } else if (tab === "replies") {
                tabContentHtml = userReplies.length ? userReplies.map(r => `
                    <div style="padding:12px 14px; border-bottom:1px solid rgba(255,255,255,0.07);">
                        <div style="font-size:0.74rem; color:#9ca3af; margin-bottom:4px;">Respondió a @${r.post_author}</div>
                        <div style="font-size:0.86rem;">${renderRealTokens(r.body)}</div>
                    </div>`).join("") : `<div style="padding:24px; text-align:center; color:#9ca3af; font-size:0.85rem;">Sin respuestas aún.</div>`;
            } else {
                const mediaPosts = userPosts.filter(p => p.image_thumb);
                tabContentHtml = mediaPosts.length ? `<div style="display:grid; grid-template-columns:repeat(2, 1fr); gap:8px; padding:12px;">${mediaPosts.map(p => `<img src="${p.image_thumb}" class="${p.image_fit === 'cover' ? 'fit-cover' : 'fit-contain'}" style="width:100%; height:120px; border-radius:10px;">`).join("")}</div>`
                    : `<div style="padding:24px; text-align:center; color:#9ca3af; font-size:0.85rem;">Sin archivos multimedia.</div>`;
            }

            container.innerHTML = `
                <div class="card-box" style="padding:0; overflow:hidden; max-height:88vh; overflow-y:auto;">
                    ${coverHtml}
                    <div class="up-avatar-row">
                        <div class="up-avatar">${avatarHtml}</div>
                        <div class="up-actions">
                            ${friendBtnHtml}
                            <button type="button" class="up-btn" onclick="goBackNav(); openChat(${u.id}, '${(u.full_name || "").replace(/'/g, "")}');">Mensaje</button>
                        </div>
                    </div>
                    <div class="up-info">
                        <div class="up-name">${u.full_name}${renderBadges(u.role)}</div>
                        <div class="up-handle">@${u.username}</div>
                        ${renderRoleTag(u.role)}
                        <div class="up-meta" style="margin-top:8px;">
                            <span>${u.province || ""}${u.municipality ? ", " + u.municipality : ""}</span>
                            <span>Se unió el ${u.joined_at || "28 nov. 2026"}</span>
                        </div>
                        ${adminRoleControls}
                    </div>
                    <div class="up-tabs">
                        <div class="up-tab ${tab === 'posts' ? 'active' : ''}" onclick="switchUserProfileTab('posts')">Publicaciones</div>
                        <div class="up-tab ${tab === 'replies' ? 'active' : ''}" onclick="switchUserProfileTab('replies')">Respuestas</div>
                        <div class="up-tab ${tab === 'media' ? 'active' : ''}" onclick="switchUserProfileTab('media')">Multimedia</div>
                    </div>
                    <div>${tabContentHtml}</div>
                </div>`;
        }

        function renderAdminPanel(data) {
            const repBox = document.getElementById("adminReportsList");
            const reports = data.reports || [];
            repBox.innerHTML = reports.length ? reports.map(r => `
                <div class="comment-item" style="margin-bottom:10px;">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span style="font-weight:700; color:#ff5e7e;">Reporte #${r.id} (${r.status})</span>
                        <span style="font-size:0.72rem; color:var(--text-muted);">Por @${r.reporter_username}</span>
                    </div>
                    <div style="font-size:0.8rem; margin:4px 0;"><b>Motivo:</b> ${r.reason}</div>
                    <div style="font-size:0.8rem; color:#ffd700;"><b>Autor del post:</b> @${r.author_username}</div>
                    <div style="font-size:0.8rem; margin:4px 0;">${r.post_content || "(Publicación con imagen)"}</div>
                    <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:6px;">
                        <button type="button" class="react-chip" style="border-color:#ef4444; color:#fca5a5;" onclick="adminDeletePost(${r.post_id})">Borrar Post</button>
                        <button type="button" class="react-chip" style="border-color:#f59e0b; color:#fde047;" onclick="adminUserAction(${r.author_id}, 'kick')">Expulsar</button>
                        <button type="button" class="react-chip" style="border-color:#dc2626; color:#fca5a5;" onclick="adminUserAction(${r.author_id}, 'ban')">Banear</button>
                        <button type="button" class="react-chip" onclick="resolveReport(${r.id})">Marcar Revisado</button>
                    </div>
                </div>`).join("") : `<div style="font-size:0.8rem; color:var(--text-muted);">No hay reportes pendientes.</div>`;

            const uBox = document.getElementById("adminUsersList");
            const others = (data.other_users || []).filter(u => u.role !== "Administrador");
            uBox.innerHTML = others.length ? others.map(u => `
                <div class="comment-item" style="margin-bottom:8px;">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <div><b>${u.full_name}</b> <span style="color:#ffd700;">@${u.username}</span> ${u.banned ? '<span style="color:#ef4444;font-weight:700;">[BANEADO]</span>' : ''}</div>
                        <span style="font-size:0.74rem; color:var(--text-muted);">${u.role}</span>
                    </div>
                    <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:6px;">
                        <button type="button" class="react-chip" onclick="setRole(${u.id}, 'Colaborador')">Hacer Colaborador</button>
                        <button type="button" class="react-chip" onclick="setRole(${u.id}, 'Usuario')">Hacer Usuario</button>
                        <button type="button" class="react-chip" style="border-color:#f59e0b; color:#fde047;" onclick="adminUserAction(${u.id}, 'kick')">Expulsar</button>
                        ${u.banned ? `<button type="button" class="react-chip" style="border-color:#22c55e; color:#86efac;" onclick="adminUserAction(${u.id}, 'unban')">Desbanear</button>` : `<button type="button" class="react-chip" style="border-color:#dc2626; color:#fca5a5;" onclick="adminUserAction(${u.id}, 'ban')">Banear</button>`}
                        <button type="button" class="react-chip" style="border-color:#ef4444; color:#fca5a5;" onclick="adminUserAction(${u.id}, 'delete')">Eliminar Cuenta</button>
                    </div>
                </div>`).join("") : `<div style="font-size:0.8rem; color:var(--text-muted);">No hay otros usuarios para moderar.</div>`;

            const pBox = document.getElementById("adminPostsList");
            const posts = data.posts || [];
            pBox.innerHTML = posts.map(p => `
                <div class="comment-item" style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                    <div style="min-width:0;">
                        <div style="font-weight:700; color:#ffd700;">@${p.username}</div>
                        <div style="font-size:0.78rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${p.content || "(Imagen)"}</div>
                    </div>
                    <button type="button" class="react-chip" style="border-color:#ef4444; color:#fca5a5;" onclick="adminDeletePost(${p.id})">Borrar</button>
                </div>`).join("");
        }

        async function setRole(userId, role) {
            await fetch(`/api/users/${userId}/role`, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({role}) });
            refreshState();
        }
        async function adminUserAction(targetId, action) {
            if (action === "delete" && !confirm("¿Eliminar permanentemente esta cuenta y sus datos?")) return;
            await fetch("/api/admin/user_action", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({target_id: targetId, action}) });
            refreshState();
        }
        async function adminDeletePost(postId) {
            await fetch(`/api/admin/post/${postId}`, { method: "DELETE" });
            refreshState();
        }
        async function resolveReport(reportId) {
            await fetch(`/api/admin/reports/${reportId}/resolve`, { method: "POST" });
            refreshState();
        }

        function openSearchModal() {
            document.getElementById("search-modal").style.display = "flex";
            pushNavState("modal:search");
            runSearchFilter();
        }
        function runSearchFilter() {
            if (!currentState) return;
            const filter = document.getElementById("search-filter").value;
            const q = document.getElementById("search-query").value.trim().toLowerCase();
            const out = document.getElementById("search-results");
            let html = "";

            if (filter === "all" || filter === "users") {
                const matchedUsers = (currentState.other_users || []).filter(u => !q || u.full_name.toLowerCase().includes(q) || u.username.toLowerCase().includes(q) || (u.province || "").toLowerCase().includes(q));
                if (matchedUsers.length) {
                    html += `<div style="font-size:0.75rem; color:#ffd700; font-weight:700; margin-bottom:6px;">Usuarios</div>`;
                    html += matchedUsers.map(u => `
                        <div class="comment-item" style="display:flex; justify-content:space-between; align-items:center;">
                            <div style="cursor:pointer;" onclick="goBackNav(); openUserProfile(${u.id});"><b>${u.full_name}</b> <span style="color:#ffd700;">@${u.username}</span></div>
                            <button type="button" class="gold-btn" style="padding:4px 10px;" onclick="goBackNav(); openChat(${u.id}, '${u.full_name.replace(/'/g, "")}');">Chat</button>
                        </div>`).join("");
                }
            }
            if (filter === "all" || filter === "posts") {
                const matchedPosts = (currentState.posts || []).filter(p => !q || (p.content || "").toLowerCase().includes(q) || p.username.toLowerCase().includes(q));
                if (matchedPosts.length) {
                    html += `<div style="font-size:0.75rem; color:#ffd700; font-weight:700; margin:8px 0 6px;">Publicaciones</div>`;
                    html += matchedPosts.map(p => `
                        <div class="comment-item" style="cursor:pointer;" onclick="goBackNav(); focusPost(${p.id});">
                            <div style="font-weight:700; color:#ffd700;">@${p.username}</div>
                            <div>${renderRealTokens(p.content || "(Publicación con foto)")}</div>
                        </div>`).join("");
                }
            }
            out.innerHTML = html || `<div style="color:var(--text-muted); font-size:0.82rem; text-align:center;">Sin resultados.</div>`;
        }
        function focusPost(postId) {
            const tabs = document.querySelectorAll(".nav-tab");
            switchTab("feed", tabs[0]);
            setTimeout(() => { const el = document.getElementById(`post-${postId}`); if (el) el.scrollIntoView({behavior: "smooth", block: "center"}); }, 120);
        }

        async function openNotifInbox() {
            if (!currentState) return;
            const reactIds = (currentState.received_reactions || []).map(r => r.id);
            localStorage.setItem("busco_seen_react", JSON.stringify(reactIds));
            const mentionNotifs = currentState.mention_notifs || [];
            if (mentionNotifs.some(n => !n.is_read)) {
                await fetch("/api/notifications/mark_read", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({kind: "mentions"}) });
            }
            const bReact = document.getElementById("bubble-reactions");
            bReact.innerText = "0"; bReact.classList.remove("show");

            const titleEl = document.getElementById("tray-title");
            const bodyEl = document.getElementById("tray-body");
            titleEl.innerText = "Notificaciones";
            const rList = currentState.received_reactions || [];
            let html = "";
            if (mentionNotifs.length) {
                html += `<div style="font-size:0.74rem; color:#38bdf8; font-weight:700; margin-bottom:6px;">Menciones en comentarios</div>`;
                html += mentionNotifs.map(n => `
                    <div class="comment-item" style="cursor:pointer; ${!n.is_read ? 'border-left:3px solid #38bdf8;' : ''}" onclick="goBackNav(); focusPost(${n.post_id});">
                        <span style="color:#ffd700; font-weight:700;">@${n.actor_username}</span> te mencionó: "${renderRealTokens(n.body)}"
                    </div>`).join("");
            }
            if (rList.length) {
                html += `<div style="font-size:0.74rem; color:#ffd700; font-weight:700; margin:8px 0 6px;">Reacciones a tus publicaciones</div>`;
                html += rList.map(r => {
                    const rxObj = FB_REACTIONS[r.reaction] || FB_REACTIONS.like;
                    return `<div class="comment-item" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                        <span style="color:#ffd700; font-weight:700;">@${r.actor_username}</span> reaccionó con
                        <span class="fb-react-emoji">${rxObj.svg}</span>
                        <b>${rxObj.label}</b> a "${(r.post_preview || "").slice(0, 45)}"
                    </div>`;
                }).join("");
            }
            bodyEl.innerHTML = html || `<div style="color:var(--text-muted); font-size:0.82rem;">Aún no tienes notificaciones.</div>`;
            document.getElementById("tray-modal").style.display = "flex";
            pushNavState("modal:tray");
            refreshState();
        }

        function openMessagesInbox() {
            if (!currentState) return;
            const filteredIncoming = (currentState.incoming_messages || []).filter(m => !deletedConvPeerIds.has(m.sender_id));
            const msgIds = filteredIncoming.map(m => m.id);
            localStorage.setItem("busco_seen_msg", JSON.stringify(msgIds));
            const bMsg = document.getElementById("bubble-messages");
            bMsg.innerText = "0"; bMsg.classList.remove("show");
            lastMsgCount = 0;

            document.getElementById("msg-search-input").value = "";
            renderMessagesInboxList(filteredIncoming, "");
            document.getElementById("messages-inbox").classList.add("open");
            pushNavState("modal:inbox");
        }
        function closeMessagesInbox() { document.getElementById("messages-inbox").classList.remove("open"); }
        function filterMsgInbox() {
            if (!currentState) return;
            const q = document.getElementById("msg-search-input").value.trim().toLowerCase();
            const filteredIncoming = (currentState.incoming_messages || []).filter(m => !deletedConvPeerIds.has(m.sender_id));
            renderMessagesInboxList(filteredIncoming, q);
        }
        function renderMessagesInboxList(msgs, query) {
            const listEl = document.getElementById("messages-inbox-list");
            const byPeer = new Map();
            (msgs || []).forEach(m => { if (!byPeer.has(m.sender_id)) byPeer.set(m.sender_id, m); });
            const items = Array.from(byPeer.values()).filter(m => {
                if (!query) return true;
                return (m.sender_name || "").toLowerCase().includes(query) || (m.sender_username || "").toLowerCase().includes(query) || (m.body || "").toLowerCase().includes(query);
            });
            if (!items.length) {
                listEl.innerHTML = `<div style="padding:36px 20px; text-align:center; color:#9ca3af; font-size:0.88rem;">No tienes mensajes privados aún.<br><span style="font-size:0.76rem;">Toca el ícono de redactar arriba para iniciar un chat.</span></div>`;
                return;
            }
            listEl.innerHTML = items.map(m => {
                const avHtml = m.sender_avatar ? `<img src="${m.sender_avatar}">` : (m.sender_name || "?").charAt(0).toUpperCase();
                const preview = m.body ? m.body : (m.image_thumb ? "Imagen adjunta" : "Mensaje");
                const timeStr = m.created_at ? String(m.created_at).slice(11, 16) : "";
                return `
                <div class="msg-conv-row" onclick="closeMessagesInbox(); openChat(${m.sender_id}, '${(m.sender_name || m.sender_username || "").replace(/'/g, "")}');">
                    <div class="msg-conv-avatar">${avHtml}</div>
                    <div class="msg-conv-meta">
                        <div class="msg-conv-name"><span>${m.sender_name || m.sender_username}</span></div>
                        <div class="msg-conv-preview">${renderRealTokens(preview)}</div>
                    </div>
                    <div class="msg-conv-time">${timeStr}</div>
                </div>`;
            }).join("");
        }
        function openNewMessagePicker() {
            if (!currentState) return;
            const titleEl = document.getElementById("tray-title");
            const bodyEl = document.getElementById("tray-body");
            titleEl.innerText = "Nuevo mensaje";
            const users = currentState.other_users || [];
            bodyEl.innerHTML = users.length ? users.map(u => `
                <div class="comment-item" style="display:flex; align-items:center; gap:10px; cursor:pointer;" onclick="goBackNav(); closeMessagesInbox(); openChat(${u.id}, '${(u.full_name || "").replace(/'/g, "")}');">
                    <div class="avatar-img" style="width:36px;height:36px;font-size:0.85rem;">${u.avatar ? `<img src="${u.avatar}" style="width:100%;height:100%;border-radius:50%;object-fit:cover;">` : (u.full_name || "?").charAt(0)}</div>
                    <div><div style="font-weight:700;">${u.full_name}</div><div style="font-size:0.74rem; color:#ffd700;">@${u.username}</div></div>
                </div>`).join("") : `<div style="font-size:0.8rem; color:var(--text-muted);">No hay otros usuarios registrados.</div>`;
            document.getElementById("tray-modal").style.display = "flex";
            pushNavState("modal:tray");
        }

        async function openChat(userId, name) {
            activeChatUserId = userId;
            deletedConvPeerIds.delete(Number(userId));
            document.getElementById("chat-with-title").innerText = `Chat con ${name}`;
            document.getElementById("chat-modal").style.display = "flex";
            pushNavState("modal:chat");
            try { await fetch(`/api/chat/${userId}/open`, { method: "POST" }); } catch (e) {}
            loadChatMessages();
        }

        async function closeChatForBoth() {
            if (!activeChatUserId) return;
            const peerId = activeChatUserId;
            try { await fetch(`/api/chat/${peerId}/close_both`, { method: "POST" }); } catch (e) {}
            deletedConvPeerIds.add(Number(peerId));
            activeChatUserId = null; lastRenderedChatMsgs = [];
            document.getElementById("chat-modal").style.display = "none";
            refreshState();
        }

        function handleChatPhoto(e) {
            const file = e.target.files[0];
            if (!file) return;
            createThumbnailDataUrl(file, 480, 0.72, (thumb) => { pendingChatThumb = thumb; alert("Foto lista para enviar en el chat."); });
        }

        async function loadChatMessages() {
            if (!activeChatUserId) return;
            const res = await fetch(`/api/chat/${activeChatUserId}`);
            const data = await res.json();
            if (!data.ok) return;
            if (data.closed_by_other) {
                alert("El otro usuario cerró la conversación.");
                const peerId = activeChatUserId;
                deletedConvPeerIds.add(Number(peerId));
                activeChatUserId = null; lastRenderedChatMsgs = [];
                document.getElementById("chat-modal").style.display = "none";
                refreshState(); return;
            }
            const msgs = data.messages || [];
            if (JSON.stringify(msgs) === JSON.stringify(lastRenderedChatMsgs)) return;
            lastRenderedChatMsgs = msgs;

            const box = document.getElementById("chat-messages");
            box.innerHTML = msgs.map(m => {
                const mine = m.sender_id === currentUser.id;
                const rxEntries = Object.entries(m.reactions || {}).filter(([, c]) => c > 0);
                const rxBadges = rxEntries.map(([k, cnt]) => {
                    const obj = FB_REACTIONS[k] || FB_REACTIONS.love;
                    const isMineRx = m.my_reaction === k;
                    return `<span class="chat-rx-float ${isMineRx ? 'fb-react-burst' : ''}" title="${obj.label}"><span class="fb-react-emoji" style="width:16px;height:16px;">${obj.svg}</span><b>${cnt}</b></span>`;
                }).join("");

                return `
                <div style="display:flex; flex-direction:column; align-items:${mine ? 'flex-end' : 'flex-start'};">
                    <div class="msg-bubble ${mine ? 'msg-mine' : 'msg-theirs'}">
                        ${m.image_thumb ? `<img src="${m.image_thumb}" style="width:100%; max-height:170px; object-fit:contain; border-radius:10px; margin-bottom:4px;">` : ""}
                        ${m.body ? `<div>${renderRealTokens(m.body)}</div>` : ""}
                    </div>
                    <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-top:2px;">
                        ${rxBadges}
                        <button type="button" data-rx-trigger="1" class="chat-msg-react-btn" onclick="openReactionPicker(this, 'message', ${m.id})" title="Reaccionar al mensaje">
                            <span class="fb-react-emoji" style="width:15px;height:15px;">${FB_REACTIONS.love.svg}</span>
                            <span>Reaccionar</span>
                        </button>
                    </div>
                </div>`;
            }).join("");
            box.scrollTop = box.scrollHeight;
        }

        async function sendChatMessage() {
            if (!activeChatUserId) return;
            const inp = document.getElementById("chat-input");
            const body = inp.value.trim();
            if (!body && !pendingChatThumb) return;
            await fetch(`/api/chat/${activeChatUserId}`, {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ body, image_thumb: pendingChatThumb })
            });
            inp.value = ""; pendingChatThumb = ""; document.getElementById("chat-photo-input").value = "";
            loadChatMessages(); refreshState();
        }

        async function reactToChatMsg(msgId, reaction) {
            await fetch(`/api/messages/${msgId}/react`, {
                method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ reaction })
            });
            lastRenderedChatMsgs = []; loadChatMessages();
        }

        function toggleDrawer(open) {
            const wasOpen = document.getElementById("drawer-panel").classList.contains("open");
            document.getElementById("drawer-backdrop").style.display = open ? "block" : "none";
            document.getElementById("drawer-panel").classList.toggle("open", open);
            if (open && !wasOpen) pushNavState("drawer");
        }

        function switchTab(tabName, el, recordHistory = true) {
            document.querySelectorAll(".view-section").forEach(s => s.classList.remove("active"));
            document.getElementById(`view-${tabName}`).classList.add("active");
            document.querySelectorAll(".nav-tab").forEach(t => t.classList.remove("active"));
            if (el) el.classList.add("active");
            const extras = document.getElementById("home-top-extras");
            if (extras) extras.classList.toggle("visible", tabName === "feed");
            if (recordHistory) {
                const entry = `tab:${tabName}`;
                if (navStack[navStack.length - 1] !== entry) pushNavState(entry);
            }
        }

        function goHomeFeed() {
            closeTopOverlayOrDrawer();
            const tabs = document.querySelectorAll(".nav-tab");
            switchTab("feed", tabs[0] || null);
            window.scrollTo({ top: 0, behavior: "smooth" });
        }

        function switchTabFromDrawer(tabName) {
            document.getElementById("drawer-backdrop").style.display = "none";
            document.getElementById("drawer-panel").classList.remove("open");
            const tabs = document.querySelectorAll(".nav-tab");
            const idx = tabName === "feed" ? 0 : (tabName === "users" ? 1 : (tabName === "profile" ? 2 : -1));
            switchTab(tabName, idx >= 0 ? tabs[idx] : null);
        }

        (async function boot() {
            try {
                const res = await fetch("/api/state", { credentials: "same-origin", cache: "no-store" });
                const data = await res.json();
                if (data.logged_in) { enterApp(); return; }
            } catch (e) {}
            document.getElementById("auth-screen").style.display = "flex";
        })();
    </script>
</body>
</html>
"""

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    url = f"http://127.0.0.1:{port}"
    print(f"Servidor Busco activo en: {url}")
    if os.environ.get("OPEN_BROWSER", "0") == "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        app.run(host="0.0.0.0", port=port, debug=False)
    except OSError as e:
        if e.errno == 98:
            subprocess.run(["fuser", "-k", f"{port}/tcp"], stderr=subprocess.DEVNULL)
            app.run(host="0.0.0.0", port=port, debug=False)
        else:
            raise

import os
import base64
import binascii
import hashlib
import hmac
import json
import sqlite3
import time
import secrets
from uuid import uuid4

from core.config import DATABASE_URL, S3_BUCKET, TOKEN_SECRET
from services.checklists import default_items
from services.storage import s3
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from psycopg import connect

bearer = HTTPBearer()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
DEFAULT_DATA_REQUEST_MESSAGE = "{saudacao}! Tudo bem? Para concluirmos o onboarding da {empresa}, precisamos destas informações:\n\n{dados}\n\nAssim que puder, por favor nos envie para darmos continuidade. Caso tenha alguma dúvida, é só nos chamar! Obrigado!"
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class ClientRequest(BaseModel):
    cnpj: str = Field(max_length=18)
    name: str = Field(max_length=254)
    address: str = Field(max_length=500)
    color: str = "#ffaa00"
    template_id: str = "default-onboarding"

    @field_validator("cnpj")
    @classmethod
    def valid_cnpj(cls, value):
        value = "".join(filter(str.isdigit, value))
        if len(value) != 14:
            raise ValueError("CNPJ deve ter 14 dígitos")
        return value

    @field_validator("name", "address")
    @classmethod
    def required_text(cls, value):
        if not value.strip():
            raise ValueError("Campo obrigatório")
        return value.strip()

    @field_validator("color")
    @classmethod
    def valid_color(cls, value):
        if not value.startswith("#") or len(value) != 7:
            raise ValueError("Cor invÃ¡lida")
        return value


class ChecklistRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    items: list[dict] = Field(default_factory=list)


class TemplateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    items: list[dict] = Field(default_factory=list)


class SettingRequest(BaseModel):
    value: str = Field(min_length=1, max_length=4000)


def create_token(email):
    payload = base64.urlsafe_b64encode(json.dumps({"email": email, "exp": int(time.time()) + 28800}).encode()).rstrip(b"=")
    signature = hmac.new(TOKEN_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    return f"{payload.decode()}.{signature}"


def require_auth(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    try:
        payload, signature = credentials.credentials.rsplit(".", 1)
        expected = hmac.new(TOKEN_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not hmac.compare_digest(signature, expected) or data["exp"] < time.time():
            raise ValueError
        return data["email"]
    except (KeyError, TypeError, ValueError, binascii.Error, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Token inválido ou expirado")


def sqlite_connection():
    connection = sqlite3.connect(DATABASE_URL.removeprefix("sqlite:///"))
    connection.execute("CREATE TABLE IF NOT EXISTS users (email TEXT PRIMARY KEY, password_hash TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS clients (cnpj TEXT PRIMARY KEY, name TEXT NOT NULL, address TEXT NOT NULL, color TEXT NOT NULL DEFAULT '#ffaa00', template_id TEXT NOT NULL DEFAULT 'default-onboarding')")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(clients)")}
    if "color" not in columns:
        connection.execute("ALTER TABLE clients ADD COLUMN color TEXT NOT NULL DEFAULT '#ffaa00'")
    if "template_id" not in columns:
        connection.execute("ALTER TABLE clients ADD COLUMN template_id TEXT NOT NULL DEFAULT 'default-onboarding'")
    connection.execute("CREATE TABLE IF NOT EXISTS templates (id TEXT PRIMARY KEY, title TEXT NOT NULL, items TEXT NOT NULL)")
    connection.execute("INSERT OR IGNORE INTO templates VALUES (?, ?, ?)", ("default-onboarding", "Onboarding padrão", json.dumps(default_items())))
    connection.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("INSERT OR IGNORE INTO settings VALUES (?, ?)", ("data-request-message", DEFAULT_DATA_REQUEST_MESSAGE))
    connection.execute("CREATE TABLE IF NOT EXISTS checklists (id TEXT PRIMARY KEY, client_cnpj TEXT NOT NULL, title TEXT NOT NULL, items TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS checklist_files (id TEXT PRIMARY KEY, checklist_id TEXT NOT NULL, name TEXT NOT NULL, object_key TEXT NOT NULL, content_type TEXT, field_key TEXT)")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(checklist_files)")}
    if "field_key" not in columns:
        connection.execute("ALTER TABLE checklist_files ADD COLUMN field_key TEXT")
    connection.execute(
        "INSERT OR IGNORE INTO users VALUES (?, ?)",
        ("demo@onboarding.local", hashlib.sha256(b"onboarding123").hexdigest()),
    )
    connection.commit()
    return connection


def ensure_clients_table(cursor):
    cursor.execute("CREATE TABLE IF NOT EXISTS clients (cnpj TEXT PRIMARY KEY, name TEXT NOT NULL, address TEXT NOT NULL, color TEXT NOT NULL DEFAULT '#ffaa00', template_id TEXT NOT NULL DEFAULT 'default-onboarding')")
    cursor.execute("ALTER TABLE clients ADD COLUMN IF NOT EXISTS color TEXT NOT NULL DEFAULT '#ffaa00'")
    cursor.execute("ALTER TABLE clients ADD COLUMN IF NOT EXISTS template_id TEXT NOT NULL DEFAULT 'default-onboarding'")
    cursor.execute("CREATE TABLE IF NOT EXISTS templates (id TEXT PRIMARY KEY, title TEXT NOT NULL, items TEXT NOT NULL)")
    cursor.execute("INSERT INTO templates VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING", ("default-onboarding", "Onboarding padrão", json.dumps(default_items())))
    cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    cursor.execute("INSERT INTO settings VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", ("data-request-message", DEFAULT_DATA_REQUEST_MESSAGE))
    cursor.execute("CREATE TABLE IF NOT EXISTS checklists (id TEXT PRIMARY KEY, client_cnpj TEXT NOT NULL, title TEXT NOT NULL, items TEXT NOT NULL)")
    cursor.execute("CREATE TABLE IF NOT EXISTS checklist_files (id TEXT PRIMARY KEY, checklist_id TEXT NOT NULL, name TEXT NOT NULL, object_key TEXT NOT NULL, content_type TEXT, field_key TEXT)")
    cursor.execute("ALTER TABLE checklist_files ADD COLUMN IF NOT EXISTS field_key TEXT")


@app.get("/health")
def health(_: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("SELECT 1")
        return {"status": "ok"}
    with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/dashboard")
def dashboard(_: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            return {"clients": connection.execute("SELECT COUNT(*) FROM clients").fetchone()[0], "checklists": connection.execute("SELECT COUNT(*) FROM checklists").fetchone()[0], "files": connection.execute("SELECT COUNT(*) FROM checklist_files").fetchone()[0]}
    with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
        ensure_clients_table(cursor)
        cursor.execute("SELECT (SELECT COUNT(*) FROM clients), (SELECT COUNT(*) FROM checklists), (SELECT COUNT(*) FROM checklist_files)")
        clients, checklists, files = cursor.fetchone()
    return {"clients": clients, "checklists": checklists, "files": files}


@app.get("/settings/data-request-message")
def get_data_request_message(_: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            row = connection.execute("SELECT value FROM settings WHERE key = ?", ("data-request-message",)).fetchone()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT value FROM settings WHERE key = %s", ("data-request-message",))
            row = cursor.fetchone()
    return {"value": row[0] if row else DEFAULT_DATA_REQUEST_MESSAGE}


@app.put("/settings/data-request-message")
def update_data_request_message(setting: SettingRequest, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("data-request-message", setting.value.strip()))
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("INSERT INTO settings VALUES (%s, %s) ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value", ("data-request-message", setting.value.strip()))
    return {"value": setting.value.strip()}


@app.get("/templates")
def list_templates(_: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            rows = connection.execute("SELECT id, title, items FROM templates ORDER BY id != 'default-onboarding', title").fetchall()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT id, title, items FROM templates ORDER BY id != 'default-onboarding', title")
            rows = cursor.fetchall()
    return [{"id": row[0], "title": row[1], "items": json.loads(row[2])} for row in rows]


@app.post("/templates", status_code=status.HTTP_201_CREATED)
def create_template(template: TemplateRequest, _: str = Depends(require_auth)):
    template_id = str(uuid4())
    items = template.items or default_items()
    values = (template_id, template.title.strip(), json.dumps(items))
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("INSERT INTO templates VALUES (?, ?, ?)", values)
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("INSERT INTO templates VALUES (%s, %s, %s)", values)
    return {"id": template_id, "title": template.title.strip(), "items": items}


@app.put("/templates/{template_id}")
def update_template(template_id: str, template: TemplateRequest, _: str = Depends(require_auth)):
    values = (template.title.strip(), json.dumps(template.items), template_id)
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            updated = connection.execute("UPDATE templates SET title = ?, items = ? WHERE id = ?", values).rowcount
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("UPDATE templates SET title = %s, items = %s WHERE id = %s", values)
            updated = cursor.rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="Template não encontrado")
    return {"id": template_id, "title": template.title.strip(), "items": template.items}


@app.delete("/templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_id: str, _: str = Depends(require_auth)):
    if template_id == "default-onboarding":
        raise HTTPException(status_code=400, detail="O template padrão não pode ser excluído")
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("UPDATE clients SET template_id = 'default-onboarding' WHERE template_id = ?", (template_id,))
            deleted = connection.execute("DELETE FROM templates WHERE id = ?", (template_id,)).rowcount
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("UPDATE clients SET template_id = 'default-onboarding' WHERE template_id = %s", (template_id,))
            cursor.execute("DELETE FROM templates WHERE id = %s", (template_id,))
            deleted = cursor.rowcount
    if not deleted:
        raise HTTPException(status_code=404, detail="Template não encontrado")


@app.post("/login")
def login(credentials: LoginRequest):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            user = connection.execute("SELECT password_hash FROM users WHERE email = ?", (credentials.email,)).fetchone()
        if user and hmac.compare_digest(user[0], hashlib.sha256(credentials.password.encode()).hexdigest()):
            return {"message": "Login realizado", "access_token": create_token(credentials.email), "token_type": "bearer"}
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos")
    with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM users WHERE email = %s AND password_hash = crypt(%s, password_hash)",
            (credentials.email, credentials.password),
        )
        if cursor.fetchone():
            return {"message": "Login realizado", "access_token": create_token(credentials.email), "token_type": "bearer"}
    raise HTTPException(status_code=401, detail="E-mail ou senha inválidos")


@app.get("/clients")
def list_clients(_: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            rows = connection.execute("SELECT cnpj, name, address, color, template_id FROM clients ORDER BY name").fetchall()
        return [{"cnpj": row[0], "name": row[1], "address": row[2], "color": row[3], "template_id": row[4]} for row in rows]
    with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
        ensure_clients_table(cursor)
        cursor.execute("SELECT cnpj, name, address, color, template_id FROM clients ORDER BY name")
        return [{"cnpj": row[0], "name": row[1], "address": row[2], "color": row[3], "template_id": row[4]} for row in cursor.fetchall()]


@app.post("/clients", status_code=status.HTTP_201_CREATED)
def save_client(client: ClientRequest, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            template = connection.execute("SELECT items FROM templates WHERE id = ?", (client.template_id,)).fetchone()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT items FROM templates WHERE id = %s", (client.template_id,))
            template = cursor.fetchone()
    if not template:
        raise HTTPException(status_code=422, detail="Template não encontrado")
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute(
                "INSERT INTO clients VALUES (?, ?, ?, ?, ?) ON CONFLICT(cnpj) DO UPDATE SET name = excluded.name, address = excluded.address, color = excluded.color, template_id = excluded.template_id",
                (client.cnpj, client.name, client.address, client.color, client.template_id),
            )
        return client
    with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
        ensure_clients_table(cursor)
        cursor.execute(
            "INSERT INTO clients VALUES (%s, %s, %s, %s, %s) ON CONFLICT(cnpj) DO UPDATE SET name = EXCLUDED.name, address = EXCLUDED.address, color = EXCLUDED.color, template_id = EXCLUDED.template_id",
            (client.cnpj, client.name, client.address, client.color, client.template_id),
        )
    checklist_id = str(uuid4())
    values = (checklist_id, client.cnpj, "Onboarding", template[0])
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("INSERT INTO checklists SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM checklists WHERE client_cnpj = ?)", (*values, client.cnpj))
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("INSERT INTO checklists SELECT %s, %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM checklists WHERE client_cnpj = %s)", (*values, client.cnpj))
    return client


@app.delete("/clients/{cnpj}", status_code=status.HTTP_204_NO_CONTENT)
def delete_client(cnpj: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            files = connection.execute("SELECT object_key FROM checklist_files WHERE checklist_id IN (SELECT id FROM checklists WHERE client_cnpj = ?)", (cnpj,)).fetchall()
            connection.execute("DELETE FROM checklist_files WHERE checklist_id IN (SELECT id FROM checklists WHERE client_cnpj = ?)", (cnpj,))
            connection.execute("DELETE FROM checklists WHERE client_cnpj = ?", (cnpj,))
            deleted = connection.execute("DELETE FROM clients WHERE cnpj = ?", (cnpj,)).rowcount
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT object_key FROM checklist_files WHERE checklist_id IN (SELECT id FROM checklists WHERE client_cnpj = %s)", (cnpj,))
            files = cursor.fetchall()
            cursor.execute("DELETE FROM checklist_files WHERE checklist_id IN (SELECT id FROM checklists WHERE client_cnpj = %s)", (cnpj,))
            cursor.execute("DELETE FROM checklists WHERE client_cnpj = %s", (cnpj,))
            cursor.execute("DELETE FROM clients WHERE cnpj = %s", (cnpj,))
            deleted = cursor.rowcount
    if not deleted:
        raise HTTPException(status_code=404, detail="Cliente não encontrado")
    client = s3()
    for file in files:
        client.delete_object(Bucket=os.getenv("S3_BUCKET", "onboarding-files"), Key=file[0])


def _legacy_default_items():
    return [
        {"id": "signer", "text": "Contrato — quem vai assinar", "checked": False, "fields": [{"label": "Nome completo", "value": ""}, {"label": "Telefone", "value": ""}, {"label": "E-mail", "value": ""}, {"label": "CPF", "value": ""}]},
        {"id": "witness", "text": "Contrato — testemunha", "checked": False, "fields": [{"label": "Nome completo", "value": ""}, {"label": "Telefone", "value": ""}, {"label": "E-mail", "value": ""}]},
        {"id": "company", "text": "Empresa", "checked": False, "fields": [{"label": "CNPJ", "value": ""}, {"label": "Endereço", "value": ""}]},
        {"id": "payment", "text": "Tipo de pagamento", "checked": False, "fields": [{"label": "Pagamento", "value": "Ativo"}]},
        {"id": "materials", "text": "Materiais", "checked": False, "fields": [{"label": "Fotos, vídeos, identidade visual", "value": ""}]},
        {"id": "access-1", "text": "Acesso 1", "checked": False, "collapsed": True, "fields": [{"label": "URL", "value": ""}, {"label": "Login", "value": ""}, {"label": "Senha", "value": ""}]},
        {"id": "revenue", "text": "Relatório de faturamento", "checked": False, "fields": [{"label": "Últimos tempos", "value": ""}]},
    ]


def checklist_row(row):
    return {"id": row[0], "client_cnpj": row[1], "title": row[2], "items": json.loads(row[3])}


@app.get("/clients/{cnpj}/checklists")
def list_checklists(cnpj: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            rows = connection.execute("SELECT id, client_cnpj, title, items FROM checklists WHERE client_cnpj = ? ORDER BY rowid", (cnpj,)).fetchall()
            if not rows:
                connection.execute("INSERT INTO checklists VALUES (?, ?, ?, ?)", (str(uuid4()), cnpj, "Onboarding", json.dumps(default_items())))
                rows = connection.execute("SELECT id, client_cnpj, title, items FROM checklists WHERE client_cnpj = ? ORDER BY rowid", (cnpj,)).fetchall()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT id, client_cnpj, title, items FROM checklists WHERE client_cnpj = %s ORDER BY id", (cnpj,))
            rows = cursor.fetchall()
            if not rows:
                cursor.execute("INSERT INTO checklists VALUES (%s, %s, %s, %s)", (str(uuid4()), cnpj, "Onboarding", json.dumps(default_items())))
                cursor.execute("SELECT id, client_cnpj, title, items FROM checklists WHERE client_cnpj = %s ORDER BY id", (cnpj,))
                rows = cursor.fetchall()
    return [checklist_row(row) for row in rows]


@app.post("/clients/{cnpj}/checklists", status_code=status.HTTP_201_CREATED)
def create_checklist(cnpj: str, checklist: ChecklistRequest, _: str = Depends(require_auth)):
    checklist_id = str(uuid4())
    items = checklist.items or default_items()
    values = (checklist_id, cnpj, checklist.title.strip(), json.dumps(items))
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("INSERT INTO checklists VALUES (?, ?, ?, ?)", values)
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("INSERT INTO checklists VALUES (%s, %s, %s, %s)", values)
    return {"id": checklist_id, "client_cnpj": cnpj, "title": checklist.title.strip(), "items": items}


@app.put("/checklists/{checklist_id}")
def update_checklist(checklist_id: str, checklist: ChecklistRequest, _: str = Depends(require_auth)):
    values = (checklist.title.strip(), json.dumps(checklist.items), checklist_id)
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            updated = connection.execute("UPDATE checklists SET title = ?, items = ? WHERE id = ?", values).rowcount
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("UPDATE checklists SET title = %s, items = %s WHERE id = %s", values)
            updated = cursor.rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="Checklist não encontrada")
    return {"id": checklist_id, "title": checklist.title.strip(), "items": checklist.items}


@app.delete("/checklists/{checklist_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_checklist(checklist_id: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            files = connection.execute("SELECT object_key FROM checklist_files WHERE checklist_id = ?", (checklist_id,)).fetchall()
            connection.execute("DELETE FROM checklist_files WHERE checklist_id = ?", (checklist_id,))
            connection.execute("DELETE FROM checklists WHERE id = ?", (checklist_id,))
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT object_key FROM checklist_files WHERE checklist_id = %s", (checklist_id,))
            files = cursor.fetchall()
            cursor.execute("DELETE FROM checklist_files WHERE checklist_id = %s", (checklist_id,))
            cursor.execute("DELETE FROM checklists WHERE id = %s", (checklist_id,))
    client = s3()
    for file in files:
        client.delete_object(Bucket=os.getenv("S3_BUCKET", "onboarding-files"), Key=file[0])


@app.get("/checklists/{checklist_id}/files")
def list_files(checklist_id: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            rows = connection.execute("SELECT id, name, content_type, field_key FROM checklist_files WHERE checklist_id = ?", (checklist_id,)).fetchall()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT id, name, content_type, field_key FROM checklist_files WHERE checklist_id = %s", (checklist_id,))
            rows = cursor.fetchall()
    return [{"id": row[0], "name": row[1], "content_type": row[2], "field_key": row[3]} for row in rows]


@app.post("/checklists/{checklist_id}/files", status_code=status.HTTP_201_CREATED)
def upload_file(checklist_id: str, field_key: str = Form(""), file: UploadFile = File(...), _: str = Depends(require_auth)):
    file_id, key = str(uuid4()), f"{checklist_id}/{uuid4()}-{file.filename}"
    s3().upload_fileobj(file.file, os.getenv("S3_BUCKET", "onboarding-files"), key, ExtraArgs={"ContentType": file.content_type or "application/octet-stream"})
    values = (file_id, checklist_id, file.filename, key, file.content_type, field_key)
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            connection.execute("INSERT INTO checklist_files VALUES (?, ?, ?, ?, ?, ?)", values)
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("INSERT INTO checklist_files VALUES (%s, %s, %s, %s, %s, %s)", values)
    return {"id": file_id, "name": file.filename, "content_type": file.content_type, "field_key": field_key}


@app.get("/files/{file_id}")
def download_file(file_id: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            row = connection.execute("SELECT name, object_key, content_type FROM checklist_files WHERE id = ?", (file_id,)).fetchone()
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT name, object_key, content_type FROM checklist_files WHERE id = %s", (file_id,))
            row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado")
    obj = s3().get_object(Bucket=os.getenv("S3_BUCKET", "onboarding-files"), Key=row[1])
    return StreamingResponse(obj["Body"], media_type=row[2], headers={"Content-Disposition": f'inline; filename="{row[0]}"'})


@app.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_file(file_id: str, _: str = Depends(require_auth)):
    if DATABASE_URL.startswith("sqlite:///"):
        with sqlite_connection() as connection:
            row = connection.execute("SELECT object_key FROM checklist_files WHERE id = ?", (file_id,)).fetchone()
            connection.execute("DELETE FROM checklist_files WHERE id = ?", (file_id,))
    else:
        with connect(DATABASE_URL) as connection, connection.cursor() as cursor:
            ensure_clients_table(cursor)
            cursor.execute("SELECT object_key FROM checklist_files WHERE id = %s", (file_id,))
            row = cursor.fetchone()
            cursor.execute("DELETE FROM checklist_files WHERE id = %s", (file_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado")
    s3().delete_object(Bucket=os.getenv("S3_BUCKET", "onboarding-files"), Key=row[0])

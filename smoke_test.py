import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8001")


def request(path, data=None, token=None, method=None):
    body = json.dumps(data).encode() if data else None
    headers = {"Content-Type": "application/json"} if body else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urlopen(Request(f"{BASE_URL}{path}", data=body, headers=headers, method=method), timeout=5)


try:
    request("/health")
    raise AssertionError("Health sem token deveria retornar 401")
except HTTPError as error:
    assert error.code == 401
login = json.load(request("/login", {"email": "demo@onboarding.local", "password": "onboarding123"}))
assert login["message"] == "Login realizado"
token = login["access_token"]
assert json.load(request("/health", token=token))["status"] == "ok"
templates = json.load(request("/templates", token=token))
assert any(template["id"] == "default-onboarding" for template in templates)
template = json.load(request("/templates", {"title": "Template de teste"}, token))
template["items"] = [{"id": "teste", "text": "Campo de teste", "checked": False, "fields": []}]
assert json.load(request(f"/templates/{template['id']}", template, token, "PUT"))["items"][0]["text"] == "Campo de teste"
client = {"cnpj": "19.131.243/0001-97", "name": "Cliente de teste", "address": "São Paulo/SP", "template_id": template["id"]}
assert json.load(request("/clients", client, token))["cnpj"] == "19131243000197"
assert any(item["cnpj"] == "19131243000197" for item in json.load(request("/clients", token=token)))
assert json.load(request("/clients/19131243000197/checklists", token=token))[0]["items"][0]["text"] == "Campo de teste"
try:
    request("/clients", {"cnpj": "19131243000197", "name": "", "address": "São Paulo/SP"}, token)
    raise AssertionError("Cliente sem nome deveria retornar 422")
except HTTPError as error:
    assert error.code == 422
try:
    request("/login", {"email": "demo@onboarding.local", "password": "errada"})
    raise AssertionError("A senha inválida deveria retornar 401")
except HTTPError as error:
    assert error.code == 401

print("Smoke test passou")

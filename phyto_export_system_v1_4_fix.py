# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import re
from datetime import date, datetime
from enum import Enum
from math import ceil
from pathlib import Path
from typing import List, Optional, Dict, Tuple

# ==== BEGIN Windows/Linux friendly paths (patched) ====
from pathlib import Path as _Path
import os as _os
BASE_DIR = _Path(__file__).resolve().parent
DATA_DIR = _Path(_os.getenv("PHYTO_DATA_DIR", str(BASE_DIR / "data")))
for _d in (DATA_DIR, DATA_DIR / 'media', DATA_DIR / 'media' / 'products'):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
# ==== END Windows/Linux friendly paths (patched) ====

from fastapi import FastAPI, APIRouter, Depends, Request, Form, UploadFile, HTTPException
from fastapi.responses import RedirectResponse, FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import SQLModel, Field, Session, select, create_engine
from starlette.middleware.sessions import SessionMiddleware
from starlette.status import HTTP_302_FOUND
from passlib.hash import bcrypt
from jinja2 import Environment, DictLoader, select_autoescape
import pandas as pd

# ==========================
# Config
# ==========================
APP_TITLE = "Phyto ERP Admin"
DB_URL = "sqlite:///phyto.db"
SESSION_SECRET = os.environ.get("SESSION_SECRET", "mude-esta-chave")
# [patched] removido DATA_DIR / 'media' antigo
# [patched] removido DATA_DIR / 'media' / 'products' antigo
EXPORTER_FIXED = {
    "company": "Phyto Green Brasil Indústria e Comércio Ltda",
    "cnpj": "13.852.113/0001-67",
    "address": "221, Jose Rangel de Mesquita St – Cajamar",
    "city": "São Paulo",
    "country": "Brazil",
    "zip": "07793-720",
    "email": "export@phytogreenbrasil.com.br",
}
LOGO_PATH = "logo.png"  # se existir, será inserido nos PDFs
# Pallet padrão (mesma referência do planejamento)
PALLET_L, PALLET_W, PALLET_H = 0.8, 1.2, 1.6
PALLET_M3 = PALLET_L * PALLET_W * PALLET_H  # 1.536 m³
PALLET_BOX_CAPACITY = 60  # capacidade padrão (caixas)

# ==========================
# Modelos (SQLModel)
# ==========================
class Currency(str, Enum):
    USD = "USD"; EUR = "EUR"; BRL = "BRL"

class Incoterm(str, Enum):
    EXW = "EXW"; FCA = "FCA"; FOB = "FOB"; CFR = "CFR"; CIF = "CIF"
    CPT = "CPT"; CIP = "CIP"; DAP = "DAP"; DAT = "DAT"; DDP = "DDP"

class DocType(str, Enum):
    COMMERCIAL = "COMMERCIAL"; PROFORMA = "PROFORMA"
    PACKING_BOX = "PACKING_BOX"; PACKING_PALLET = "PACKING_PALLET"; ESPELHO = "ESPELHO"

class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True)
    name: str
    password_hash: str
    is_admin: bool = False
    active: bool = True

class Packaging(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(index=True)
    length_m: float = 0.0
    width_m: float = 0.0
    height_m: float = 0.0
    units_per_box: Optional[int] = 1
    net_weight_per_unit_kg: Optional[float] = None
    gross_weight_per_box_kg: Optional[float] = None

class Product(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(index=True)
    code_alt: Optional[str] = None
    name: str
    ncm: Optional[str] = None
    hs_code: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    format: Optional[str] = None  # 300ML / 1L / 500GR
    net_weight_per_unit_kg: Optional[float] = None
    gross_weight_per_unit_kg: Optional[float] = None
    packaging_id: Optional[int] = Field(default=None, foreign_key="packaging.id")
    photo_path: Optional[str] = None

class PriceList(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    currency: Currency = Currency.USD
    active: bool = True
    created_at: datetime = Field(default_factory=datetime.utcnow)
    description: Optional[str] = None

class PriceListItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    price_list_id: int = Field(foreign_key="pricelist.id", index=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    price: float

class Bank(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    currency: Currency
    intermediary_bank: Optional[str] = None
    intermediary_swift: Optional[str] = None
    beneficiary_bank: str
    beneficiary_swift: str
    iban: Optional[str] = None
    details_charge: Optional[str] = "OUR"

class Client(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    role: str  # "PAYER" | "CONSIGNEE"
    company_name: str
    address1: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    contact_person: Optional[str] = None
    email: Optional[str] = None
    brand: Optional[str] = None

class Location(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str  # "AIRPORT" | "PORT"
    code: str
    name: str

class Document(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    doc_type: DocType
    number: Optional[str] = None
    date: date
    incoterm: Incoterm = Incoterm.EXW
    currency: Currency = Currency.USD
    exchange_rate: Optional[float] = None
    price_list_id: Optional[int] = Field(default=None, foreign_key="pricelist.id")
    payer_id: Optional[int] = Field(default=None, foreign_key="client.id")
    consignee_id: Optional[int] = Field(default=None, foreign_key="client.id")
    airport_loading_id: Optional[int] = Field(default=None, foreign_key="location.id")
    airport_discharge_id: Optional[int] = Field(default=None, foreign_key="location.id")
    awb: Optional[str] = None
    due: Optional[str] = None  # DU-E
    discount_value: float = 0.0
    total_amount: float = 0.0
    total_final: float = 0.0
    # Novos campos administrativos:
    order_no: Optional[str] = None
    danfe_no: Optional[str] = None
    shipment_no: Optional[str] = None
    broker: Optional[str] = None
    sales_exec: Optional[str] = None

class DocumentItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", index=True)
    product_id: int = Field(foreign_key="product.id")
    line_no: int
    description: str
    hs_code: Optional[str] = None
    units: int
    unit_price: float
    amount: float
    boxes: Optional[int] = None
    pallet: Optional[int] = None
    # Novo:
    is_bonus: bool = False

# ==========================
# DB / engine + migrações simples
# ==========================
engine = create_engine(DB_URL, echo=False)

def init_db():
    SQLModel.metadata.create_all(engine)
    migrate_db()

def _table_columns(conn, table: str) -> List[str]:
    res = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    return [r[1] for r in res]  # name col

def migrate_db():
    """Migrações simples via ALTER TABLE para SQLite. Idempotente."""
    with engine.connect() as conn:
        # Document: novos campos
        cols = _table_columns(conn, "document")
        add_cols: List[Tuple[str, str]] = []
        if "airport_discharge_id" not in cols:
            add_cols.append(("airport_discharge_id", "INTEGER"))
        if "exchange_rate" not in cols:
            add_cols.append(("exchange_rate", "REAL"))
        for c in ("order_no", "danfe_no", "shipment_no", "broker", "sales_exec"):
            if c not in cols:
                add_cols.append((c, "TEXT"))
        for name, typ in add_cols:
            try:
                conn.exec_driver_sql(f"ALTER TABLE document ADD COLUMN {name} {typ}")
            except Exception:
                pass
        # DocumentItem: is_bonus
        cols_di = _table_columns(conn, "documentitem")
        if "is_bonus" not in cols_di:
            try:
                conn.exec_driver_sql("ALTER TABLE documentitem ADD COLUMN is_bonus BOOLEAN DEFAULT 0")
            except Exception:
                pass

# ==========================
# Templates (Jinja2)
# ==========================
BASE_CSS = """
body { font-family: Arial, sans-serif; margin: 0; }
header { background:#0a5; color:#fff; padding:10px 16px; }
nav a { color:#fff; margin-right:12px; text-decoration:none; }
.container { padding: 16px; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #ccc; padding: 6px; font-size: 14px; }
th { background: #f0f0f0; }
.right { text-align:right; }
.btn { background:#0a5; color:#fff; border:none; padding:6px 10px; cursor:pointer; text-decoration:none; }
.btn.secondary { background:#666; }
input, select { padding:6px; margin:4px 0; }
form.inline { display:inline; }
.row { display:flex; gap:12px; flex-wrap: wrap; }
.col { flex:1; min-width:280px; }
.alert { background:#ffe6e6; color:#900; padding:8px 10px; margin:10px 0; border:1px solid #f0b0b0; border-radius:4px; }
.photo { max-width: 64px; max-height:64px; display:block; border:1px solid #ccc; }
small.muted { color:#777; }
hr.soft { border:none; border-top:1px solid #eee; margin:12px 0; }
.badge { display:inline-block; padding:2px 6px; border-radius:4px; font-size:12px; background:#eee; }
.badge.ok { background:#d0f0d0; }
.badge.warn { background:#ffe0a8; }
.badge.info { background:#d8e8ff; }

.form-vertical {max-width: 920px;}
.form-vertical .form-group { margin: 8px 0 12px; }
.form-vertical label { display:block; font-weight:600; margin-bottom:4px; }
.form-vertical input[type=text],
.form-vertical input[type=date],
.form-vertical input[type=number],
.form-vertical select { width:100%; box-sizing:border-box; }
.form-vertical .section { margin-top:18px; border-left:4px solid #0a5; padding-left:8px; }
.form-actions { margin: 14px 0; display:flex; gap:8px; flex-wrap:wrap; }
.table-wrap { overflow:auto; }

"""

TEMPLATES: Dict[str, str] = {
"base.html": """
<!doctype html>
<html lang="pt-br">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{{ title or 'Phyto ERP' }}</title>
  <style>{{ base_css }}</style>
</head>
<body>
<header>
  <div style="display:flex; justify-content:space-between; align-items:center;">
    <div><b>{{ app_title }}</b> <small class="badge">v1.4</small></div>
    <nav>
      <a href="/">Dashboard</a>
      <a href="/products">Produtos</a>
      <a href="/price-lists">Tabelas de Preço</a>
      <a href="/clients">Clientes</a>
      <a href="/locations">Locais</a>
      <a href="/banks">Bancos</a>
      <a href="/reports">Relatórios</a>
      <a href="/documents/new">Novo Documento</a>
      <a href="/logout">Sair</a>
    </nav>
  </div>
</header>
<div class="container">
  {% block content %}{% endblock %}
</div>
</body>
</html>
""",

"login.html": """
<!doctype html><html lang="pt-br"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Login - Phyto ERP</title>
<style>{{ base_css }}</style></head><body>
<div style="max-width:360px;margin:8% auto;background:#fff;padding:16px;border-radius:6px;box-shadow:0 2px 8px rgba(0,0,0,.1)">
  <h2>Login</h2>
  {% if error %}<div class="alert">{{ error }}</div>{% endif %}
  <form method="post">
    <label>E-mail</label>
    <input type="text" name="email" required />
    <label>Senha</label>
    <input type="password" name="password" required />
    <button class="btn" type="submit">Entrar</button>
  </form>
</div></body></html>
""",

"dashboard.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Dashboard</h2>
<div class="row">
  <div class="col">
    <h3>Atalhos</h3>
    <p>
      <a class="btn" href="/documents/new">+ Documento</a>
      <a class="btn secondary" href="/import/xlsm">Importar XLSM</a>
    </p>
  </div>
  <div class="col">
    <h3>Exportador</h3>
    <p><b>{{ exporter.company }}</b><br>
    CNPJ: {{ exporter.cnpj }}<br>
    {{ exporter.address }} - {{ exporter.city }} - {{ exporter.country }} - CEP {{ exporter.zip }}<br>
    {{ exporter.email }}</p>
  </div>
</div>
{% endblock %}
""",

"products.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Produtos</h2>
<p>
  <a class="btn" href="/products/new">+ Novo Produto</a>
  <form action="/import/products" method="post" enctype="multipart/form-data" class="inline">
    <input type="file" name="file" accept=".csv,.xls,.xlsx,.xlsm" required />
    <button class="btn" type="submit">Importar (CSV/XLSX/XLSM)</button>
  </form>
</p>
<table>
  <thead><tr>
    <th>ID</th><th>Foto</th><th>Código</th><th>Nome</th><th>Marca</th><th>Formato</th><th>NCM</th><th>HS</th><th>Embalagem</th>
  </tr></thead>
  <tbody>
  {% for p in products %}
  <tr>
    <td>{{ p.id }}</td>
    <td>{% if p.photo %}<img class="photo" src="/media/{{ p.photo }}"/>{% endif %}</td>
    <td><a href="/products/{{ p.id }}/edit">{{ p.code }}</a></td>
    <td>{{ p.name }}</td>
    <td>{{ p.brand or '' }}</td>
    <td>{{ p.format or '' }}</td>
    <td>{{ p.ncm or '' }}</td>
    <td>{{ p.hs_code or '' }}</td>
    <td>{{ p.pack_code or '' }}</td>
  </tr>
  {% endfor %}
  </tbody>
</table>
{% endblock %}
""",

"product_form.html": """
{% extends 'base.html' %}
{% block content %}
<h2>{{ 'Editar Produto #' ~ prod.id if prod else 'Novo Produto' }}</h2>
<form method="post" enctype="multipart/form-data">
  <div style="display:grid;grid-template-columns:repeat(4,minmax(180px,1fr));gap:12px">
    <div><label>Código</label><input name="code" value="{{ prod.code if prod else '' }}" required /></div>
    <div><label>Nome</label><input name="name" value="{{ prod.name if prod else '' }}" required /></div>
    <div><label>Marca</label><input name="brand" value="{{ prod.brand if prod else '' }}" /></div>
    <div><label>Categoria</label><input name="category" value="{{ prod.category if prod else '' }}" /></div>
    <div><label>Formato</label><input name="format" value="{{ prod.format if prod else '' }}" /></div>
    <div><label>NCM</label><input name="ncm" value="{{ prod.ncm if prod else '' }}" /></div>
    <div><label>HS Code</label><input name="hs_code" value="{{ prod.hs_code if prod else '' }}" /></div>
    <div><label>Peso Líquido/Un (kg)</label><input type="number" step="0.001" name="net_weight_per_unit_kg" value="{{ prod.net_weight_per_unit_kg or '' }}" /></div>
    <div><label>Peso Bruto/Un (kg)</label><input type="number" step="0.001" name="gross_weight_per_unit_kg" value="{{ prod.gross_weight_per_unit_kg or '' }}" /></div>
    <div>
      <label>Embalagem (caixa)</label>
      <select name="packaging_id">
        <option value="">--</option>
        {% for pkg in packages %}
        <option value="{{ pkg.id }}" {% if prod and prod.packaging_id==pkg.id %}selected{% endif %}>
          {{ pkg.code }} ({{ '%.3f'|format(pkg.length_m) }} x {{ '%.3f'|format(pkg.width_m) }} x {{ '%.3f'|format(pkg.height_m) }})
        </option>
        {% endfor %}
      </select>
    </div>
    <div><label>Foto do Produto</label><input type="file" name="photo" accept="image/*" /></div>
  </div>
  <p><button class="btn" type="submit">Salvar</button> <a class="btn secondary" href="/products">Voltar</a></p>
</form>
{% if prod %}
<hr class="soft"><h3>Preços por Tabela</h3>
<form class="inline" method="post" action="/products/{{ prod.id }}/set-price">
  <label>Tabela</label>
  <select name="price_list_id" required>
    {% for pl in price_lists %}<option value="{{ pl.id }}">{{ pl.name }} ({{ pl.currency }})</option>{% endfor %}
  </select>
  <label>Preço</label><input type="number" step="0.01" name="price" required />
  <button class="btn" type="submit">Definir</button>
</form>
<table>
  <thead><tr><th>Tabela</th><th>Moeda</th><th>Preço</th></tr></thead>
  <tbody>
  {% for row in prod_prices %}
    <tr><td>{{ row.pl_name }}</td><td>{{ row.currency }}</td><td class="right">{{ '%.2f'|format(row.price) }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% endif %}
{% endblock %}
""",

"clients.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Clientes</h2>
<form action="/import/clients" method="post" enctype="multipart/form-data" class="inline">
  <input type="file" name="file" accept=".csv" required />
  <button class="btn" type="submit">Importar CSV</button>
</form>
<table>
  <thead><tr><th>ID</th><th>Role</th><th>Company</th><th>Cidade</th><th>Estado</th><th>País</th><th>Contato</th><th>Email</th><th>Marca</th></tr></thead>
  <tbody>
  {% for c in clients %}
  <tr>
    <td>{{ c.id }}</td>
    <td>{{ c.role }}</td>
    <td>{{ c.company_name }}</td>
    <td>{{ c.city or '' }}</td>
    <td>{{ c.state or '' }}</td>
    <td>{{ c.country or '' }}</td>
    <td>{{ c.contact_person or '' }}</td>
    <td>{{ c.email or '' }}</td>
    <td>{{ c.brand or '' }}</td>
  </tr>
  {% endfor %}
  </tbody>
</table>
{% endblock %}
""",

"locations.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Locais</h2>
<table>
  <thead><tr><th>ID</th><th>Tipo</th><th>Código</th><th>Nome</th></tr></thead>
  <tbody>
    {% for l in locations %}
    <tr><td>{{ l.id }}</td><td>{{ l.kind }}</td><td>{{ l.code }}</td><td>{{ l.name }}</td></tr>
    {% endfor %}
  </tbody>
</table>
{% endblock %}
""",

"banks.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Bancos / Instruções de Pagamento</h2>
<table>
  <thead><tr><th>Moeda</th><th>Intermediário</th><th>SWIFT</th><th>Beneficiário</th><th>SWIFT</th><th>IBAN</th><th>Charge</th></tr></thead>
  <tbody>
    {% for b in banks %}
    <tr>
      <td>{{ b.currency }}</td>
      <td>{{ b.intermediary_bank or '-' }}</td>
      <td>{{ b.intermediary_swift or '-' }}</td>
      <td>{{ b.beneficiary_bank }}</td>
      <td>{{ b.beneficiary_swift }}</td>
      <td>{{ b.iban or '-' }}</td>
      <td>{{ b.details_charge or '-' }}</td>
    </tr>
    {% endfor %}
  </tbody>
</table>
{% endblock %}
""",

"price_lists.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Tabelas de Preço</h2>
<form method="post" action="/price-lists" class="inline">
  <input name="name" placeholder="Nome da Tabela" required />
  <select name="currency"><option>USD</option><option>EUR</option><option>BRL</option></select>
  <input name="description" placeholder="Descrição (opcional)" />
  <button class="btn" type="submit">+ Criar</button>
</form>
<table>
  <thead><tr><th>ID</th><th>Nome</th><th>Moeda</th><th>Ativa</th><th>Criada</th></tr></thead>
  <tbody>
  {% for pl in price_lists %}
    <tr>
      <td>{{ pl.id }}</td>
      <td>{{ pl.name }}</td>
      <td>{{ pl.currency }}</td>
      <td>{{ 'Sim' if pl.active else 'Não' }}</td>
      <td>{{ pl.created_at }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% endblock %}
""",

"doc_form.html": """
{% extends 'base.html' %}
{% block content %}
<h2>{{ 'Documento #' ~ doc.id if doc else 'Novo Documento' }}</h2>
<form method="post" action="{{ '/documents' if not doc else ('/documents/' ~ doc.id ~ '/update') }}" class="form-vertical">
  <h3 class="section">Dados do Documento</h3>
  <div class="form-group"><label>Tipo *</label>
    <select name="doc_type" required>
    {% for dt in ['COMMERCIAL','PROFORMA'] %}<option value="{{ dt }}" {% if doc and doc.doc_type==dt %}selected{% endif %}>{{ dt }}</option>{% endfor %}
    </select>
  </div>
  <div class="form-group"><label>Número</label><input name="number" value="{{ doc.number if doc else '' }}" /></div>
  <div class="form-group"><label>Data *</label><input type="date" name="date" value="{{ doc.date if doc else '' }}" required /></div>
  <div class="form-group"><label>Incoterm *</label>
    <select name="incoterm" required>
    {% for it in ['EXW','FCA','FOB','CFR','CIF','CPT','CIP','DAP','DAT','DDP'] %}<option value="{{ it }}" {% if doc and doc.incoterm==it %}selected{% endif %}>{{ it }}</option>{% endfor %}
    </select>
  </div>
  <div class="form-group"><label>Moeda *</label>
    <select name="currency" required>
    {% for cur in ['USD','EUR','BRL'] %}<option value="{{ cur }}" {% if doc and doc.currency==cur %}selected{% endif %}>{{ cur }}</option>{% endfor %}
    </select>
  </div>
  <div class="form-group"><label>Taxa de Câmbio</label>
    <input type="number" step="0.0001" name="exchange_rate" value="{{ doc.exchange_rate if doc else '' }}" placeholder="Ex.: 5.4321 (Tabela → Documento)" />
    <small class="muted">Preencha somente se a moeda da Tabela de Preço for diferente da moeda do Documento.</small>
  </div>
  <div class="form-group"><label>Tabela de Preço</label>
    <select name="price_list_id">
      <option value="">--</option>
      {% for pl in price_lists %}<option value="{{ pl.id }}" {% if doc and doc.price_list_id==pl.id %}selected{% endif %}>{{ pl.name }} ({{ pl.currency }})</option>{% endfor %}
    </select>
  </div>
  <div class="form-group"><label>Desconto</label><input type="number" step="0.01" name="discount_value" value="{{ doc.discount_value if doc else '0' }}" /></div>

  <h3 class="section">Partes</h3>
  <div class="form-group"><label>Payer *</label>
    <select name="payer_id" required>{% for p in payers %}<option value="{{ p.id }}" {% if doc and doc.payer_id==p.id %}selected{% endif %}>{{ p.company_name }}</option>{% endfor %}</select>
  </div>
  <div class="form-group"><label>Consignee *</label>
    <select name="consignee_id" required>{% for c in consignees %}<option value="{{ c.id }}" {% if doc and doc.consignee_id==c.id %}selected{% endif %}>{{ c.company_name }}</option>{% endfor %}</select>
  </div>

  <h3 class="section">Logística</h3>
  <div class="form-group"><label>Airport of Loading *</label>
    <select name="airport_loading_id" required>{% for a in airports %}<option value="{{ a.id }}" {% if doc and doc.airport_loading_id==a.id %}selected{% endif %}>{{ a.code }} - {{ a.name }}</option>{% endfor %}</select>
  </div>
  <div class="form-group"><label>Airport of Discharge</label>
    <select name="airport_discharge_id">
      <option value="">--</option>
      {% for a in airports %}<option value="{{ a.id }}" {% if doc and doc.airport_discharge_id==a.id %}selected{% endif %}>{{ a.code }} - {{ a.name }}</option>{% endfor %}
    </select>
  </div>
  <div class="form-group"><label>AWB</label><input name="awb" value="{{ doc.awb if doc else '' }}" /></div>
  <div class="form-group"><label>DU-E</label><input name="due" value="{{ doc.due if doc else '' }}" /></div>

  <h3 class="section">Informações Internas</h3>
  <div class="form-group"><label>Nº Pedido</label><input name="order_no" value="{{ doc.order_no if doc else '' }}" /></div>
  <div class="form-group"><label>Nº DANFE</label><input name="danfe_no" value="{{ doc.danfe_no if doc else '' }}" /></div>
  <div class="form-group"><label>Shipment</label><input name="shipment_no" value="{{ doc.shipment_no if doc else '' }}" /></div>
  <div class="form-group"><label>Corretora</label><input name="broker" value="{{ doc.broker if doc else '' }}" placeholder="FAIR / ADVANCED / ..." /></div>
  <div class="form-group"><label>Executivo de Vendas</label><input name="sales_exec" value="{{ doc.sales_exec if doc else '' }}" /></div>

  <div class="form-actions">
    <button class="btn" type="submit">Salvar</button>
    {% if doc %}
      <a class="btn secondary" href="/documents/{{ doc.id }}/pdf/invoice">PDF Invoice</a>
      <a class="btn secondary" href="/documents/{{ doc.id }}/pdf/proforma">PDF Proforma</a>
      <a class="btn secondary" href="/documents/{{ doc.id }}/pdf/packing_boxes">PDF Packing (Boxes)</a>
      <a class="btn secondary" href="/documents/{{ doc.id }}/pdf/packing_pallet">PDF Packing (Pallet)</a>
      <a class="btn secondary" href="/documents/{{ doc.id }}/pdf/espelho">PDF Espelho</a>
    {% endif %}
  </div>
</form>

{% if doc %}
  <hr class="soft"/>
  <h3>Itens</h3>
  <form method="post" action="/documents/{{ doc.id }}/items" class="form-vertical">
    <div class="form-group"><label>Produto *</label>
      <select name="product_id" required>{% for p in products %}<option value="{{ p.id }}">{{ p.code }} - {{ p.name }}</option>{% endfor %}</select>
    </div>
    <div class="form-group"><label>Unidades *</label><input type="number" name="units" min="1" required /></div>
    <div class="form-group"><label>Preço Unitário</label><input type="number" step="0.01" name="unit_price" placeholder="se vazio, usa da Tabela (conversão por câmbio se necessário)" /></div>
    <div class="form-group"><label><input type="checkbox" name="is_bonus" /> Bonificação (não soma no total)</label></div>
    <div class="form-actions"><button class="btn" type="submit">Adicionar</button></div>
  </form>
  <div class="table-wrap">
    <table>
      <thead><tr><th>#</th><th>Descrição</th><th>HS</th><th class="right">UNITS</th><th class="right">UNIT PRICE</th><th class="right">AMOUNT</th><th>Bonus?</th></tr></thead>
      <tbody>
      {% for it in items %}
        <tr>
          <td class="right">{{ it.line_no }}</td>
          <td>{{ it.description }}</td>
          <td class="right">{{ it.hs_code or '' }}</td>
          <td class="right">{{ it.units }}</td>
          <td class="right">{{ '%.2f' % it.unit_price }}</td>
          <td class="right">{{ '%.2f' % it.amount }}</td>
          <td>{{ 'Sim' if it.is_bonus else 'Não' }}</td>
        </tr>
      {% endfor %}
      <tr><td colspan="5" class="right"><b>TOTAL AMOUNT</b></td><td class="right">{{ '%.2f' % doc.total_amount }}</td><td></td></tr>
      <tr><td colspan="5" class="right">DISCOUNT</td><td class="right">{{ '%.2f' % doc.discount_value }}</td><td></td></tr>
      <tr><td colspan="5" class="right"><b>TOTAL</b></td><td class="right"><b>{{ '%.2f' % doc.total_final }}</b></td><td></td></tr>
      </tbody>
    </table>
  </div>
{% endif %}
{% endblock %}
""",

"reports.html": """
{% extends 'base.html' %}
{% block content %}
<h2>Relatórios</h2>
<form method="get" action="/reports" class="inline">
  <label>De</label><input type="date" name="d0" value="{{ d0 or '' }}" />
  <label>Até</label><input type="date" name="d1" value="{{ d1 or '' }}" />
  <label>Marca</label><input name="brand" value="{{ brand or '' }}" />
  <label>País</label><input name="country" value="{{ country or '' }}" />
  <label>Cliente</label><input name="client" value="{{ client or '' }}" />
  <label>Tipo</label>
  <select name="doc_type"><option value="">--</option>{% for dt in ['COMMERCIAL','PROFORMA'] %}<option value="{{ dt }}" {% if doc_type==dt %}selected{% endif %}>{{ dt }}</option>{% endfor %}</select>
  <label>Modo</label>
  <select name="mode"><option value="summary" {% if mode=='summary' %}selected{% endif %}>Resumo</option><option value="detailed" {% if mode=='detailed' %}selected{% endif %}>Detalhado</option></select>
  {% if mode=='summary' %}
  <label>Agrupar</label>
  <select name="group"><option value="product" {% if group=='product' %}selected{% endif %}>Produto</option><option value="brand" {% if group=='brand' %}selected{% endif %}>Marca</option><option value="client" {% if group=='client' %}selected{% endif %}>Cliente</option><option value="country" {% if group=='country' %}selected{% endif %}>País</option></select>
  {% endif %}
  <button class="btn" type="submit">Filtrar</button>
  <a class="btn secondary" href="/reports.csv?mode={{ mode }}&d0={{ d0 or '' }}&d1={{ d1 or '' }}&brand={{ brand or '' }}&country={{ country or '' }}&client={{ client or '' }}&doc_type={{ doc_type or '' }}&group={{ group or 'product' }}">CSV</a>
  <a class="btn secondary" href="/reports.xlsx?mode={{ mode }}&d0={{ d0 or '' }}&d1={{ d1 or '' }}&brand={{ brand or '' }}&country={{ country or '' }}&client={{ client or '' }}&doc_type={{ doc_type or '' }}&group={{ group or 'product' }}">Excel</a>
</form>

{% if mode=='summary' %}
  <table>
    <thead><tr>{% for head in headers %}<th>{{ head }}</th>{% endfor %}</tr></thead>
    <tbody>
      {% for row in rows %}
      <tr>
        {% for h in headers %}
          {% set v = row.get(h) %}
          <td class="right"{% if loop.index0==0 %} style="text-align:left"{% endif %}>{{ v }}</td>
        {% endfor %}
      </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <div style="overflow:auto; max-width:100%">
    <table style="min-width:1200px">
      <thead><tr>{% for head in headers %}<th>{{ head }}</th>{% endfor %}</tr></thead>
      <tbody>
        {% for row in rows %}
        <tr>
          {% for h in headers %}
            {% set v = row.get(h) %}
            <td class="right"{% if loop.index0==0 %} style="text-align:left"{% endif %}>{{ v }}</td>
          {% endfor %}
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
  <p><small class="muted">Linhas marcadas com <b>IS_BONUS = 1</b> não entram no total financeiro do documento, mas aparecem no relatório detalhado.</small></p>
{% endif %}
{% endblock %}
""",
}

env = Environment(loader=DictLoader(TEMPLATES), autoescape=select_autoescape())
# Torna o CSS e o título disponíveis em todos os templates
env.globals['base_css'] = BASE_CSS
env.globals['app_title'] = APP_TITLE

# ==========================
# Sessão / App
# ==========================
SESSION_KEY = "user_id"
app = FastAPI(title=APP_TITLE)
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET)
# Monta static/media (nota: DATA_DIR / 'media' está em /mnt/data)
app.mount("/static", StaticFiles(directory="."), name="static")
app.mount("/media", StaticFiles(directory=str(DATA_DIR / 'media')), name="media")

def get_session():
    with Session(engine) as session:
        yield session

# ==========================
# Auth
# ==========================
auth_router = APIRouter()

@auth_router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return HTMLResponse(env.get_template("login.html").render(error=None))

@auth_router.post("/login", response_class=HTMLResponse)
def login(request: Request, email: str = Form(...), password: str = Form(...), session: Session = Depends(get_session)):
    user = session.exec(select(User).where(User.email == email)).first()
    if not user or not bcrypt.verify(password, user.password_hash) or not user.active:
        html = env.get_template("login.html").render(error="Usuário ou senha inválidos.")
        return HTMLResponse(content=html, status_code=400)
    request.session[SESSION_KEY] = user.id
    return RedirectResponse("/", status_code=HTTP_302_FOUND)

@auth_router.get("/logout")
def logout(request: Request):
    request.session.pop(SESSION_KEY, None)
    return RedirectResponse("/login", status_code=HTTP_302_FOUND)

def require_login(request: Request, session: Session = Depends(get_session)) -> User:
    uid = request.session.get(SESSION_KEY)
    if not uid:
        raise HTTPException(status_code=401, detail="Login requerido")
    user = session.get(User, uid)
    if not user or not user.active:
        raise HTTPException(status_code=401, detail="Login requerido")
    return user

def require_admin(user: User = Depends(require_login)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Acesso restrito")
    return user

app.include_router(auth_router)

# ==========================
# Regras de negócio / utilidades
# ==========================

def recalc_totals(session: Session, doc_id: int) -> Document:
    """Soma apenas itens NÃO bonificados."""
    items = session.exec(select(DocumentItem).where(DocumentItem.document_id == doc_id)).all()
    total = sum(i.amount for i in items if not i.is_bonus)
    doc = session.get(Document, doc_id)
    doc.total_amount = total
    doc.total_final = total - (doc.discount_value or 0)
    session.add(doc)
    session.commit()
    return doc

def calc_packing_for_item(session: Session, item: DocumentItem):
    """Calcula dados logísticos do item (por linha do documento)."""
    prod = session.get(Product, item.product_id)
    if not prod or not prod.packaging_id:
        return None
    pkg = session.get(Packaging, prod.packaging_id)
    if not pkg:
        return None
    upb = pkg.units_per_box or 1
    boxes = ceil(item.units / upb) if upb > 0 else None
    m3_box = (pkg.length_m or 0.0) * (pkg.width_m or 0.0) * (pkg.height_m or 0.0)
    total_m3 = (boxes or 0) * m3_box
    net_unit = prod.net_weight_per_unit_kg or 0.0
    peso_liq_total = net_unit * item.units
    peso_bruto_total = (pkg.gross_weight_per_box_kg or 0.0) * (boxes or 0)
    return {
        "boxes": boxes,
        "m3_box": m3_box,
        "total_m3": total_m3,
        "peso_liq_total": peso_liq_total,
        "peso_bruto_total": peso_bruto_total,
        "pkg_code": pkg.code,
        "L": pkg.length_m, "W": pkg.width_m, "H": pkg.height_m,
        "units_per_box": upb,
        "net_unit": net_unit,
        "gross_box": pkg.gross_weight_per_box_kg or 0.0,
    }

def distribute_boxes_into_pallets(boxes: int, capacity_per_pallet: int = PALLET_BOX_CAPACITY):
    pallets = []
    remaining = boxes
    p = 1
    while remaining > 0:
        take = min(remaining, capacity_per_pallet)
        pallets.append({"pallet_no": p, "boxes": take})
        remaining -= take
        p += 1
    return pallets

# ==========================
# PDFs (ReportLab)
# ==========================

def ensure_outdir() -> Path:
    out = BASE_DIR / "out"; out.mkdir(exist_ok=True)
    return out

def draw_header(c, title: str):
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, 800, title)
    c.setFont("Helvetica", 9)
    c.drawString(40, 785, f"Emitido em: {datetime.now().strftime('%d/%m/%Y %H:%M')}")

def draw_logo(c):
    try:
        path = Path(LOGO_PATH)
        if path.exists():
            c.drawImage(str(path), 440, 770, width=120, preserveAspectRatio=True, mask='auto')
    except Exception:
        pass

def exporter_block(c):
    y = 760
    c.setFont("Helvetica-Bold", 10); c.drawString(40, y, "EXPORTER"); c.setFont("Helvetica", 9); y -= 12
    c.drawString(40, y, EXPORTER_FIXED["company"]); y -= 12
    c.drawString(40, y, f"CNPJ: {EXPORTER_FIXED['cnpj']}"); y -= 12
    c.drawString(40, y, f"{EXPORTER_FIXED['address']}"); y -= 12
    c.drawString(40, y, f"{EXPORTER_FIXED['city']} - {EXPORTER_FIXED['country']} - {EXPORTER_FIXED['zip']}"); y -= 12
    c.drawString(40, y, EXPORTER_FIXED['email'])
    return y - 16

def block_text(c, x, y, title, lines: List[str]):
    c.setFont("Helvetica-Bold", 10); c.drawString(x, y, title)
    c.setFont("Helvetica", 9); yy = y - 12
    for ln in lines:
        c.drawString(x, yy, ln); yy -= 12
    return yy - 10

def render_pdf(session: Session, doc_id: int, kind: str) -> str:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas as rl_canvas
    except Exception as e:
        raise HTTPException(500, f"ReportLab não instalado: {e}")

    doc = session.get(Document, doc_id)
    items = session.exec(select(DocumentItem).where(DocumentItem.document_id == doc_id).order_by(DocumentItem.line_no)).all()
    bank = session.exec(select(Bank).where(Bank.currency == doc.currency)).first()
    payer = session.get(Client, doc.payer_id) if doc.payer_id else None
    consignee = session.get(Client, doc.consignee_id) if doc.consignee_id else None
    airport_loading = session.get(Location, doc.airport_loading_id) if doc.airport_loading_id else None
    airport_discharge = session.get(Location, doc.airport_discharge_id) if doc.airport_discharge_id else None

    outdir = ensure_outdir(); filename = outdir / f"{kind}_{doc_id}.pdf"
    c = rl_canvas.Canvas(str(filename), pagesize=A4)

    title_map = {
        "invoice": "COMMERCIAL INVOICE",
        "proforma": "PROFORMA INVOICE",
        "packing_boxes": "PACKING LIST - BOXES",
        "packing_pallet": "PACKING LIST - PALLET",
        "espelho": "ESPELHO DA INVOICE",
    }
    draw_header(c, title_map.get(kind, kind.upper())); draw_logo(c)
    y = exporter_block(c)

    # Payer/Consignee
    payer_lines = []
    if payer:
        payer_lines = [
            f"PAYER: {payer.company_name}",
            payer.address1 or "",
            f"{(payer.city or '')}{', ' + payer.state if payer.state else ''}{', ' + payer.country if payer.country else ''}",
            f"Contato: {payer.contact_person or ''} Email: {payer.email or ''}",
        ]
    consignee_lines = []
    if consignee:
        consignee_lines = [
            f"CONSIGNEE: {consignee.company_name}",
            consignee.address1 or "",
            f"{(consignee.city or '')}{', ' + consignee.state if consignee.state else ''}{', ' + consignee.country if consignee.country else ''}",
            f"Contato: {consignee.contact_person or ''} Email: {consignee.email or ''}",
        ]
    if payer_lines:
        y = block_text(c, 40, y, "PAYER", payer_lines)
    if consignee_lines:
        y = block_text(c, 300, y+34, "CONSIGNEE", consignee_lines)

    # Info
    info_lines = [
        f"INCOTERMS: {doc.incoterm}",
        f"CURRENCY: {doc.currency}" + (f" EXCHANGE RATE: {doc.exchange_rate}" if doc.exchange_rate else ""),
        f"DATE: {doc.date.strftime('%d/%m/%Y')}",
        f"ORDER: {doc.order_no or ''} DANFE: {doc.danfe_no or ''} SHIPMENT: {doc.shipment_no or ''}",
        f"AWB: {doc.awb or ''} DUE: {doc.due or ''}",
        f"BROKER: {doc.broker or ''} SALES EXEC: {doc.sales_exec or ''}",
        f"AIRPORT OF LOADING: {airport_loading.code if airport_loading else ''}",
        f"AIRPORT OF DISCHARGE: {airport_discharge.code if airport_discharge else ''}",
    ]
    y = block_text(c, 40, y, "DETAILS", info_lines)

    if kind in ("invoice", "proforma"):
        # Cabeçalho
        c.setFont("Helvetica-Bold", 9)
        headers = ["Item", "Description", "HS Code", "Units", "Unit Price", "Amount"]
        colx = [40, 80, 330, 410, 460, 520]
        for i, h in enumerate(headers): c.drawString(colx[i], y, h)
        y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)

        # Listas separadas (PROFORMA terá seção de BONIFICAÇÃO)
        normal_items = [it for it in items if not it.is_bonus]
        bonus_items = [it for it in items if it.is_bonus]

        def draw_items(list_items, ycur):
            for it in list_items:
                if ycur < 120:
                    c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); ycur = exporter_block(c)
                    ycur = block_text(c, 40, ycur, "DETAILS", info_lines)
                    c.setFont("Helvetica-Bold", 9)
                    for i, hh in enumerate(headers): c.drawString(colx[i], ycur, hh)
                    ycur -= 6; c.line(40, ycur, 560, ycur); ycur -= 12; c.setFont("Helvetica", 9)
                c.drawRightString(70, ycur, str(it.line_no))
                c.drawString(80, ycur, it.description)
                c.drawRightString(395, ycur, it.hs_code or "")
                c.drawRightString(445, ycur, f"{it.units}")
                c.drawRightString(505, ycur, f"{it.unit_price:.2f}")
                c.drawRightString(560, ycur, f"{it.amount:.2f}")
                ycur -= 14
            return ycur

        # Desenha itens normais
        y = draw_items(normal_items, y)
        # Totais monetários
        y -= 6; c.line(400, y, 560, y); y -= 14
        c.drawRightString(520, y, "TOTAL AMOUNT"); c.drawRightString(560, y, f"{doc.total_amount:.2f}"); y -= 14
        c.drawRightString(520, y, "DISCOUNT"); c.drawRightString(560, y, f"{doc.discount_value:.2f}"); y -= 14
        c.setFont("Helvetica-Bold", 10); c.drawRightString(520, y, "TOTAL"); c.drawRightString(560, y, f"{doc.total_final:.2f}")
        c.setFont("Helvetica", 9); y -= 18

        # Totais logísticos (considera TODOS os itens, inclusive bônus)
        tot_boxes = tot_m3 = tot_net = tot_gross = 0.0
        for it in items:
            calc = calc_packing_for_item(session, it)
            if not calc:
                continue
            tot_boxes += (calc["boxes"] or 0)
            tot_m3 += calc["total_m3"]
            tot_net += calc["peso_liq_total"]
            tot_gross += calc["peso_bruto_total"]
        c.line(40, y, 560, y); y -= 12
        c.drawString(40, y, f"BOXES: {int(tot_boxes)} NET WEIGHT (kg): {tot_net:.2f} GROSS WEIGHT (kg): {tot_gross:.2f} VOLUME (m³): {tot_m3:.3f}")
        y -= 16

        # PROFORMA: seção de Bonificação
        if kind == "proforma" and bonus_items:
            c.setFont("Helvetica-Bold", 10); c.drawString(40, y, "BONIFICATION (no charge)"); y -= 12
            c.setFont("Helvetica-Bold", 9)
            for i, h in enumerate(headers): c.drawString(colx[i], y, h)
            y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)
            y = draw_items(bonus_items, y)

        # Instruções de pagamento
        if bank:
            if y < 140:
                c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); y = exporter_block(c)
                y = block_text(c, 40, y, "DETAILS", info_lines)
            c.setFont("Helvetica-Bold", 10); c.drawString(40, y, f"Payment Instructions ({doc.currency})"); y -= 12
            c.setFont("Helvetica", 9)
            if bank.intermediary_bank:
                c.drawString(40, y, f"Intermediary Bank: {bank.intermediary_bank} ({bank.intermediary_swift or '-'})"); y -= 12
            c.drawString(40, y, f"Beneficiary Bank: {bank.beneficiary_bank} ({bank.beneficiary_swift})"); y -= 12
            if bank.iban:
                c.drawString(40, y, f"IBAN: {bank.iban}"); y -= 12
            c.drawString(40, y, f"Details Charge: {bank.details_charge or '-'}")

    elif kind == "packing_boxes":
        c.setFont("Helvetica-Bold", 9)
        headers = ["CX", "Produto", "Pack", "L", "W", "H", "M³/Caixa", "Caixas", "M³ Total", "Kg Liq", "Kg Bruto"]
        colx = [40, 80, 270, 315, 345, 370, 405, 455, 505, 545, 585]
        for i, h in enumerate(headers): c.drawString(colx[i], y, h)
        y -= 6; c.line(40, y, 580, y); y -= 12; c.setFont("Helvetica", 9)
        total_m3_sum = total_liq_sum = total_bruto_sum = 0.0
        for it in items:
            calc = calc_packing_for_item(session, it)
            if not calc:
                continue
            if y < 120:
                c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); y = exporter_block(c)
                c.setFont("Helvetica-Bold", 9)
                for i, h in enumerate(headers): c.drawString(colx[i], y, h)
                y -= 6; c.line(40, y, 580, y); y -= 12; c.setFont("Helvetica", 9)
            c.drawRightString(colx[0]+20, y, str(it.line_no))
            c.drawString(colx[1], y, it.description[:28])
            c.drawString(colx[2], y, calc["pkg_code"])
            c.drawRightString(colx[3]+20, y, f"{calc['L']:.3f}")
            c.drawRightString(colx[4]+20, y, f"{calc['W']:.3f}")
            c.drawRightString(colx[5]+20, y, f"{calc['H']:.3f}")
            c.drawRightString(colx[6]+35, y, f"{calc['m3_box']:.3f}")
            c.drawRightString(colx[7]+25, y, str(calc['boxes']))
            c.drawRightString(colx[8]+35, y, f"{calc['total_m3']:.3f}")
            c.drawRightString(colx[9]+25, y, f"{calc['peso_liq_total']:.2f}")
            c.drawRightString(colx[10], y, f"{calc['peso_bruto_total']:.2f}")
            total_m3_sum += calc['total_m3']
            total_liq_sum += calc['peso_liq_total']
            total_bruto_sum += calc['peso_bruto_total']
            y -= 14
        y -= 6; c.line(380, y, 580, y); y -= 14
        c.drawRightString(540, y, "Totais:"); y -= 14
        c.drawRightString(colx[8]+35, y, f"{total_m3_sum:.3f}")
        c.drawRightString(colx[9]+25, y, f"{total_liq_sum:.2f}")
        c.drawRightString(colx[10], y, f"{total_bruto_sum:.2f}")

    elif kind == "packing_pallet":
        # Agrega por pallet com subtotais
        pallets: Dict[int, Dict] = {}
        for it in items:
            calc = calc_packing_for_item(session, it)
            if not calc or not calc["boxes"]:
                continue
            parts = distribute_boxes_into_pallets(calc["boxes"] or 0, capacity_per_pallet=PALLET_BOX_CAPACITY)
            for part in parts:
                pno = part["pallet_no"]
                b = part["boxes"]
                m3_part = b * (calc["m3_box"] or 0.0)
                units_in_part = b * (calc["units_per_box"] or 1)
                net_part = (calc["net_unit"] or 0.0) * units_in_part
                gross_part = (calc["gross_box"] or 0.0) * b
                rec = pallets.setdefault(pno, {"boxes":0, "m3":0.0, "net":0.0, "gross":0.0, "lines":[]})
                rec["boxes"] += b; rec["m3"] += m3_part; rec["net"] += net_part; rec["gross"] += gross_part
                rec["lines"].append((it.description[:60], b, m3_part, net_part, gross_part))
        c.setFont("Helvetica-Bold", 9)
        headers = ["Pallet", "Produto", "Caixas", "m³ (parcial)", "Kg Líq (parcial)", "Kg Bruto (parcial)"]
        colx = [50, 120, 440, 500, 540, 585]
        for i, h in enumerate(headers): c.drawString(colx[i], y, h)
        y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)
        for pno in sorted(pallets.keys()):
            rec = pallets[pno]
            for (desc, b, m3p, netp, grossp) in rec["lines"]:
                if y < 120:
                    c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); y = exporter_block(c)
                    c.setFont("Helvetica-Bold", 9)
                    for i, h in enumerate(headers): c.drawString(colx[i], y, h)
                    y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)
                c.drawRightString(colx[0], y, str(pno))
                c.drawString(colx[1], y, desc)
                c.drawRightString(colx[2], y, str(b))
                c.drawRightString(colx[3], y, f"{m3p:.3f}")
                c.drawRightString(colx[4], y, f"{netp:.2f}")
                c.drawRightString(colx[5], y, f"{grossp:.2f}")
                y -= 14
            if y < 120:
                c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); y = exporter_block(c)
            c.setFont("Helvetica-Bold", 9)
            c.drawRightString(520, y, f"Subtotal Pallet {pno} (Capacidade ref.: {PALLET_M3:.3f} m³)")
            y -= 12; c.setFont("Helvetica", 9)
            c.drawRightString(colx[2], y, str(rec["boxes"]))
            c.drawRightString(colx[3], y, f"{rec['m3']:.3f}")
            c.drawRightString(colx[4], y, f"{rec['net']:.2f}")
            c.drawRightString(colx[5], y, f"{rec['gross']:.2f}")
            y -= 18

    elif kind == "espelho":
        c.setFont("Helvetica-Bold", 9)
        headers = ["Item", "Descrição", "Quant", "Disponível", "Observação"]
        colx = [50, 90, 420, 480, 520]
        for i, h in enumerate(headers): c.drawString(colx[i], y, h)
        y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)
        for it in items:
            if y < 120:
                c.showPage(); draw_header(c, title_map[kind]); draw_logo(c); y = exporter_block(c)
                c.setFont("Helvetica-Bold", 9)
                for i, h in enumerate(headers): c.drawString(colx[i], y, h)
                y -= 6; c.line(40, y, 560, y); y -= 12; c.setFont("Helvetica", 9)
            c.drawRightString(colx[0], y, str(it.line_no))
            c.drawString(colx[1], y, it.description[:50])
            c.drawRightString(colx[2], y, str(it.units))
            c.drawString(colx[3], y, "__")
            c.drawString(colx[4], y, "_______________")
            y -= 14
    c.showPage(); c.save()
    return str(filename)

# ==========================
# Rotas Web
# ==========================
web = APIRouter()

@web.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(require_login)):
    return env.get_template("dashboard.html").render(exporter=EXPORTER_FIXED)

# ----- Produtos -----
@web.get("/products", response_class=HTMLResponse)
def products_page(request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    prods = session.exec(select(Product).order_by(Product.name)).all()
    rows = []
    for p in prods:
        pack_code = ""
        if p.packaging_id:
            pkg = session.get(Packaging, p.packaging_id)
            pack_code = pkg.code if pkg else ""
        rows.append({
            "id": p.id, "code": p.code, "name": p.name, "ncm": p.ncm,
            "hs_code": p.hs_code, "pack_code": pack_code, "brand": p.brand,
            "format": p.format, "photo": p.photo_path
        })
    return env.get_template("products.html").render(products=rows)

@web.get("/products/new", response_class=HTMLResponse)
def new_product_page(request: Request, user: User = Depends(require_admin), session: Session = Depends(get_session)):
    packages = session.exec(select(Packaging).order_by(Packaging.code)).all()
    return env.get_template("product_form.html").render(prod=None, packages=packages, price_lists=[], prod_prices=[])

@web.post("/products/new")
@web.post("/products/{prod_id}/edit")
def save_product(request: Request, prod_id: Optional[int] = None,
                 code: str = Form(...), name: str = Form(...), brand: str = Form(None), category: str = Form(None),
                 format: str = Form(None), ncm: str = Form(None), hs_code: str = Form(None),
                 net_weight_per_unit_kg: float = Form(None), gross_weight_per_unit_kg: float = Form(None),
                 packaging_id: str = Form(None), photo: UploadFile = None,
                 user: User = Depends(require_admin), session: Session = Depends(get_session)):
    p = session.get(Product, prod_id) if prod_id else None
    if not p:
        p = Product(code=code, name=name)
    p.code = code; p.name = name
    p.brand = brand; p.category = category; p.format = format
    p.ncm = ncm; p.hs_code = hs_code or ((ncm or "")[:6] or None)
    p.net_weight_per_unit_kg = float(net_weight_per_unit_kg) if net_weight_per_unit_kg not in (None, "") else None
    p.gross_weight_per_unit_kg = float(gross_weight_per_unit_kg) if gross_weight_per_unit_kg not in (None, "") else None
    p.packaging_id = int(packaging_id) if packaging_id else None
    if photo and photo.filename:
        ext = os.path.splitext(photo.filename)[1].lower()
        safe = f"{code}{ext}".replace("/", "_").replace("\\","_")
        from pathlib import Path as __P; dest = (DATA_DIR / 'media' / 'products' / safe)
        with open(dest, "wb") as f:
            f.write(photo.file.read())
        p.photo_path = f"products/{safe}"
    session.add(p); session.commit(); session.refresh(p)
    return RedirectResponse(f"/products/{p.id}/edit", status_code=HTTP_302_FOUND)

@web.get("/products/{prod_id}/edit", response_class=HTMLResponse)
def edit_product(prod_id: int, request: Request, user: User = Depends(require_admin), session: Session = Depends(get_session)):
    p = session.get(Product, prod_id)
    packages = session.exec(select(Packaging).order_by(Packaging.code)).all()
    # preços atuais do produto
    pl_items = session.exec(select(PriceListItem).where(PriceListItem.product_id == prod_id)).all()
    price_rows = []
    for it in pl_items:
        pl = session.get(PriceList, it.price_list_id)
        price_rows.append({"pl_name": pl.name if pl else "", "currency": pl.currency if pl else "", "price": it.price})
    price_lists = session.exec(select(PriceList).order_by(PriceList.name)).all()
    return env.get_template("product_form.html").render(prod=p, packages=packages, price_lists=price_lists, prod_prices=price_rows)

@web.post("/products/{prod_id}/set-price")
def set_product_price(prod_id: int, price_list_id: int = Form(...), price: float = Form(...),
                      user: User = Depends(require_admin), session: Session = Depends(get_session)):
    it = session.exec(select(PriceListItem).where(PriceListItem.price_list_id==price_list_id, PriceListItem.product_id==prod_id)).first()
    if not it:
        it = PriceListItem(price_list_id=price_list_id, product_id=prod_id, price=float(price))
    else:
        it.price = float(price)
    session.add(it); session.commit()
    return RedirectResponse(f"/products/{prod_id}/edit", status_code=HTTP_302_FOUND)

@web.post("/import/products")
def import_products(file: UploadFile, session: Session = Depends(get_session), user: User = Depends(require_admin)):
    fname = (file.filename or "").lower()
    if fname.endswith(".csv"):
        df = pd.read_csv(file.file)
    else:
        df = pd.read_excel(file.file)
    # Colunas opcionais reconhecidas para pesos/embalagem:
    # code, name, brand, category, format, ncm, hs_code,
    # pack_code, length_m, width_m, height_m, units_per_box, gross_weight_per_box_kg,
    # net_weight_per_unit_kg, gross_weight_per_unit_kg
    for _, r in df.iterrows():
        code = str(r.get("code") or "").strip(); name = str(r.get("name") or "").strip()
        if not code or not name:
            continue
        # Packaging (se informado)
        pack_code = r.get("pack_code"); pkg = None
        if pd.notna(pack_code):
            pkg = session.exec(select(Packaging).where(Packaging.code==str(pack_code))).first()
            if not pkg:
                pkg = Packaging(
                    code=str(pack_code),
                    length_m=float(r.get("length_m", 0) or 0),
                    width_m=float(r.get("width_m", 0) or 0),
                    height_m=float(r.get("height_m", 0) or 0),
                    units_per_box=int(r.get("units_per_box", 1) or 1),
                    gross_weight_per_box_kg=(float(r.get("gross_weight_per_box_kg", 0) or 0) or None),
                )
                session.add(pkg); session.commit(); session.refresh(pkg)
        prod = session.exec(select(Product).where(Product.code==code)).first() or Product(code=code, name=name)
        prod.name = name
        if pd.notna(r.get("brand")): prod.brand = str(r.get("brand"))
        if pd.notna(r.get("category")): prod.category = str(r.get("category"))
        if pd.notna(r.get("format")): prod.format = str(r.get("format"))
        ncm = str(r.get("ncm")) if pd.notna(r.get("ncm")) else prod.ncm
        prod.ncm = ncm
        prod.hs_code = (str(r.get("hs_code")) if pd.notna(r.get("hs_code")) else ((ncm or "")[:6] or None))
        if pd.notna(r.get("net_weight_per_unit_kg")):
            prod.net_weight_per_unit_kg = float(r.get("net_weight_per_unit_kg") or 0) or None
        if pd.notna(r.get("gross_weight_per_unit_kg")):
            prod.gross_weight_per_unit_kg = float(r.get("gross_weight_per_unit_kg") or 0) or None
        if pkg:
            prod.packaging_id = pkg.id
        session.add(prod); session.commit()
    return RedirectResponse("/products", status_code=HTTP_302_FOUND)

# ----- Tabelas de Preço -----
@web.get("/price-lists", response_class=HTMLResponse)
def price_lists_page(request: Request, user: User = Depends(require_admin), session: Session = Depends(get_session)):
    pls = session.exec(select(PriceList).order_by(PriceList.created_at.desc())).all()
    return env.get_template("price_lists.html").render(price_lists=pls)

@web.post("/price-lists")
def create_price_list(name: str = Form(...), currency: Currency = Form(...), description: str = Form(None),
                      user: User = Depends(require_admin), session: Session = Depends(get_session)):
    session.add(PriceList(name=name, currency=currency, description=description)); session.commit()
    return RedirectResponse("/price-lists", status_code=HTTP_302_FOUND)

# ----- Clientes -----
@web.get("/clients", response_class=HTMLResponse)
def clients_page(request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    clients = session.exec(select(Client).order_by(Client.company_name)).all()
    return env.get_template("clients.html").render(clients=clients)

@web.post("/import/clients")
def import_clients_csv(file: UploadFile, session: Session = Depends(get_session), user: User = Depends(require_admin)):
    df = pd.read_csv(file.file)
    # Esperado: role,company_name,address1,city,state,country,contact_person,email,brand
    for _, r in df.iterrows():
        role = str(r.get("role") or "").upper(); name = str(r.get("company_name") or "").strip()
        if role not in ("PAYER","CONSIGNEE") or not name:
            continue
        c = Client(
            role=role, company_name=name,
            address1=r.get("address1"), city=r.get("city"), state=r.get("state"), country=r.get("country"),
            contact_person=r.get("contact_person"), email=r.get("email"), brand=r.get("brand")
        ); session.add(c); session.commit()
    return RedirectResponse("/clients", status_code=HTTP_302_FOUND)

# ----- Locais / Bancos -----
@web.get("/locations", response_class=HTMLResponse)
def locations_page(request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    locs = session.exec(select(Location).order_by(Location.kind, Location.code)).all()
    return env.get_template("locations.html").render(locations=locs)

@web.get("/banks", response_class=HTMLResponse)
def banks_page(request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    banks = session.exec(select(Bank)).all()
    return env.get_template("banks.html").render(banks=banks)

# ----- Documentos -----
@web.get("/documents/new", response_class=HTMLResponse)
def new_document_page(request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    payers = session.exec(select(Client).where(Client.role=="PAYER")).all()
    consignees = session.exec(select(Client).where(Client.role=="CONSIGNEE")).all()
    airports = session.exec(select(Location).where(Location.kind=="AIRPORT")).all()
    price_lists = session.exec(select(PriceList).where(PriceList.active==True)).all()
    return env.get_template("doc_form.html").render(doc=None, payers=payers, consignees=consignees, airports=airports, price_lists=price_lists)

@web.post("/documents")
def create_document(doc_type: DocType = Form(...), number: str = Form(None), date: str = Form(...),
                    incoterm: Incoterm = Form(...), currency: Currency = Form(...),
                    exchange_rate: Optional[float] = Form(None),
                    payer_id: int = Form(...), consignee_id: int = Form(...),
                    airport_loading_id: int = Form(...), airport_discharge_id: Optional[int] = Form(None),
                    awb: str = Form(None), due: str = Form(None), discount_value: float = Form(0.0), price_list_id: Optional[int] = Form(None),
                    # Extras:
                    order_no: str = Form(None), danfe_no: str = Form(None), shipment_no: str = Form(None), broker: str = Form(None), sales_exec: str = Form(None),
                    session: Session = Depends(get_session), user: User = Depends(require_login)):
    d = Document(
        doc_type=doc_type, number=number,
        date=datetime.strptime(date, "%Y-%m-%d").date(),
        incoterm=incoterm, currency=currency,
        exchange_rate=(float(exchange_rate) if exchange_rate not in (None, "") else None),
        payer_id=payer_id, consignee_id=consignee_id,
        airport_loading_id=airport_loading_id, airport_discharge_id=(int(airport_discharge_id) if airport_discharge_id else None),
        awb=awb, due=due, discount_value=discount_value,
        price_list_id=price_list_id,
        order_no=order_no, danfe_no=danfe_no, shipment_no=shipment_no, broker=broker, sales_exec=sales_exec
    )
    session.add(d); session.commit(); session.refresh(d)
    return RedirectResponse(f"/documents/{d.id}/edit", status_code=HTTP_302_FOUND)

@web.get("/documents/{doc_id}/edit", response_class=HTMLResponse)
def edit_document(doc_id: int, request: Request, user: User = Depends(require_login), session: Session = Depends(get_session)):
    doc = session.get(Document, doc_id)
    items = session.exec(select(DocumentItem).where(DocumentItem.document_id==doc_id).order_by(DocumentItem.line_no)).all()
    payers = session.exec(select(Client).where(Client.role=="PAYER")).all()
    consignees = session.exec(select(Client).where(Client.role=="CONSIGNEE")).all()
    airports = session.exec(select(Location).where(Location.kind=="AIRPORT")).all()
    products = session.exec(select(Product).order_by(Product.name)).all()
    price_lists = session.exec(select(PriceList).where(PriceList.active==True)).all()
    return env.get_template("doc_form.html").render(doc=doc, items=items, payers=payers, consignees=consignees, airports=airports, products=products, price_lists=price_lists)

@web.post("/documents/{doc_id}/update")
def update_document(doc_id: int, doc_type: DocType = Form(...), number: str = Form(None), date: str = Form(...),
                    incoterm: Incoterm = Form(...), currency: Currency = Form(...),
                    exchange_rate: Optional[float] = Form(None),
                    payer_id: int = Form(...), consignee_id: int = Form(...),
                    airport_loading_id: int = Form(...), airport_discharge_id: Optional[int] = Form(None),
                    awb: str = Form(None), due: str = Form(None), discount_value: float = Form(0.0), price_list_id: Optional[int] = Form(None),
                    order_no: str = Form(None), danfe_no: str = Form(None), shipment_no: str = Form(None), broker: str = Form(None), sales_exec: str = Form(None),
                    session: Session = Depends(get_session), user: User = Depends(require_login)):
    d = session.get(Document, doc_id)
    d.doc_type = doc_type; d.number = number
    d.date = datetime.strptime(date, "%Y-%m-%d").date()
    d.incoterm = incoterm; d.currency = currency
    d.exchange_rate = (float(exchange_rate) if exchange_rate not in (None, "") else None)
    d.payer_id = payer_id; d.consignee_id = consignee_id
    d.airport_loading_id = airport_loading_id
    d.airport_discharge_id = (int(airport_discharge_id) if airport_discharge_id else None)
    d.awb = awb; d.due = due
    d.discount_value = discount_value
    d.price_list_id = price_list_id
    d.order_no = order_no; d.danfe_no = danfe_no; d.shipment_no = shipment_no; d.broker = broker; d.sales_exec = sales_exec
    session.add(d); session.commit()
    recalc_totals(session, doc_id)
    return RedirectResponse(f"/documents/{doc_id}/edit", status_code=HTTP_302_FOUND)

@web.post("/documents/{doc_id}/items")
def add_item(doc_id: int, product_id: int = Form(...), units: int = Form(...), unit_price: Optional[float] = Form(None),
             is_bonus: Optional[str] = Form(None),
             session: Session = Depends(get_session), user: User = Depends(require_login)):
    prod = session.get(Product, product_id)
    line_no = 1 + len(session.exec(select(DocumentItem).where(DocumentItem.document_id==doc_id)).all())
    # Determina preço
    if unit_price in (None, ""):
        doc = session.get(Document, doc_id)
        price = 0.0
        if doc.price_list_id:
            it = session.exec(select(PriceListItem).where(PriceListItem.price_list_id==doc.price_list_id, PriceListItem.product_id==product_id)).first()
            price = it.price if it else 0.0
        # Conversão de moeda se necessário (Tabela -> Documento)
        pl = session.get(PriceList, doc.price_list_id) if doc.price_list_id else None
        if pl and pl.currency != doc.currency:
            if not doc.exchange_rate:
                raise HTTPException(400, "Defina a Taxa de Câmbio no documento (Tabela → Documento).")
            price = price * float(doc.exchange_rate)
        unit_price = price
    # Bonificação: se marcado, zera preço/amount
    bonus = bool(is_bonus)  # checkbox retorna 'on'
    effective_unit_price = 0.0 if bonus else float(unit_price or 0.0)
    amount = (units or 0) * effective_unit_price
    di = DocumentItem(
        document_id=doc_id, product_id=product_id, line_no=line_no,
        description=f"{prod.code} - {prod.name}",
        hs_code=((prod.hs_code or (prod.ncm or "")[:6]) or None),
        units=units, unit_price=effective_unit_price, amount=amount,
        is_bonus=bonus
    )
    session.add(di); session.commit()
    recalc_totals(session, doc_id)
    return RedirectResponse(f"/documents/{doc_id}/edit", status_code=HTTP_302_FOUND)

@web.get("/documents/{doc_id}/pdf/{kind}")
def get_pdf(doc_id: int, kind: str, session: Session = Depends(get_session), user: User = Depends(require_login)):
    if kind not in ("invoice","proforma","packing_boxes","packing_pallet","espelho"):
        raise HTTPException(400, "Tipo de PDF inválido")
    path = render_pdf(session, doc_id, kind)
    return FileResponse(path, filename=os.path.basename(path), media_type="application/pdf")

# ----- Import XLSM (BASE DE DADOS) -----
@web.get("/import/xlsm", response_class=HTMLResponse)
def import_xlsm_form(request: Request, user: User = Depends(require_admin)):
    html = """
    <html><body style='font-family:Arial;padding:16px'>
      <h2>Importar XLSM (BASE DE DADOS)</h2>
      <form method='post' enctype='multipart/form-data'>
        <input type='file' name='file' accept='.xls,.xlsx,.xlsm' required />
        <button class='btn' type='submit'>Importar</button>
      </form>
      <p><a href='/'>Voltar</a></p>
    </body></html>"""
    return HTMLResponse(html)

@web.post("/import/xlsm")
def import_xlsm(file: UploadFile, session: Session = Depends(get_session), user: User = Depends(require_admin)):
    # Lê aba BASE DE DADOS conforme planilha enviada
    df = pd.read_excel(file.file, sheet_name="BASE DE DADOS", engine="openpyxl")
    df.columns = [str(c).strip().upper() for c in df.columns]

    def norm(x):
        return (str(x).strip() if pd.notna(x) else "")

    def guess_pack_code(cx: str) -> str:
        # Procura padrão (CX 02), mantendo os parênteses
        m = re.search(r"\(CX\s*\d+\)", cx.upper())
        return m.group(0) if m else (cx[:10].strip() or "CX")

    def guess_units_per_box(cx: str) -> int:
        # Tenta achar C/12 ou C/ 12
        m = re.search(r"C/\s*(\d+)", cx.upper())
        return int(m.group(1)) if m else 1

    def guess_format(name: str) -> str:
        m = re.search(r"(\d+\s*ML|\d+\s*GR|\d+(?:[\.,]\d+)?\s*L)", name.upper())
        if not m: return ""
        f = m.group(1).replace(" LITRO","L").replace(" L","L").replace(" GR","GR").replace(" ML","ML")
        return f.replace(" ", "")

    def guess_brand(name: str) -> str:
        t = name.split(" ", 1)[0].strip(); return t if t and t == t.upper() else ""

    for _, r in df.iterrows():
        code = norm(r.get("CODIGO")); name = norm(r.get("NOME"))
        if not code or not name:
            continue
        ncm = norm(r.get("NCM")) or None; hs_code = (ncm or "")[:6] or None
        cx_raw = norm(r.get("CX"))
        length_m = float(r.get("LENGTH")) if pd.notna(r.get("LENGTH")) else 0.0
        width_m = float(r.get("WIDTH")) if pd.notna(r.get("WIDTH")) else 0.0
        height_m = float(r.get("HEIGHT")) if pd.notna(r.get("HEIGHT")) else 0.0
        pack_code = guess_pack_code(cx_raw) if cx_raw else ""; units_per_box = guess_units_per_box(cx_raw) if cx_raw else 1
        # Packaging
        pkg = None
        if pack_code:
            pkg = session.exec(select(Packaging).where(Packaging.code==pack_code)).first()
            if not pkg:
                pkg = Packaging(code=pack_code, length_m=length_m, width_m=width_m, height_m=height_m, units_per_box=units_per_box)
                session.add(pkg); session.commit(); session.refresh(pkg)
        # Product
        prod = session.exec(select(Product).where(Product.code==code)).first() or Product(code=code, name=name)
        prod.name = name; prod.ncm = ncm; prod.hs_code = hs_code
        if pkg: prod.packaging_id = pkg.id
        fmt = guess_format(name); br = guess_brand(name)
        if fmt: prod.format = fmt
        if br: prod.brand = br
        session.add(prod); session.commit()
    return RedirectResponse("/products", status_code=HTTP_302_FOUND)

# ----- Relatórios -----
def reports_page(request: Request, d0: Optional[str] = None, d1: Optional[str] = None,
                 brand: Optional[str] = None, country: Optional[str] = None, group: str = "product",
                 user: User = Depends(require_login), session: Session = Depends(get_session)):
    q = select(DocumentItem, Document, Product, Client).join(Document, DocumentItem.document_id==Document.id)
    q = q.join(Product, DocumentItem.product_id==Product.id, isouter=True)
    q = q.join(Client, Document.consignee_id==Client.id, isouter=True)
    rows = session.exec(q).all()

    # filtros
    def in_period(d: date) -> bool:
        if d0 and d < datetime.strptime(d0, "%Y-%m-%d").date(): return False
        if d1 and d > datetime.strptime(d1, "%Y-%m-%d").date(): return False
        return True

    data = []
    for di, d, p, c in rows:
        if not in_period(d.date): continue
        if brand and (not p or not p.brand or brand.lower() not in p.brand.lower()): continue
        if country and (not c or not c.country or country.lower() not in c.country.lower()): continue
        data.append({
            "product": f"{p.code if p else ''} - {p.name if p else ''}",
            "brand": p.brand if p else "",
            "client": c.company_name if c else "",
            "country": c.country if c else "",
            "units": di.units or 0,
            "amount": di.amount or 0.0,
        })

    # agrega
    from collections import defaultdict
    agg = defaultdict(lambda: {"UNITS":0, "AMOUNT":0.0})

    def key(row):
        if group=="brand": return row["brand"] or "N/A"
        if group=="client": return row["client"] or "N/A"
        if group=="country": return row["country"] or "N/A"
        return row["product"]

    for r in data:
        k = key(r)
        agg[k]["UNITS"] += r["units"]
        agg[k]["AMOUNT"] += r["amount"]

    headers = ["CHAVE","UNITS","AMOUNT"]
    table = [{"CHAVE": k, **v} for k,v in agg.items()]
    return env.get_template("reports.html").render(headers=headers, rows=table,
                                                    d0=d0, d1=d1, brand=brand, country=country, group=group)

    q = q.join(Product, DocumentItem.product_id==Product.id, isouter=True)
    q = q.join(Client, Document.consignee_id==Client.id, isouter=True)
    rows = session.exec(q).all()

    def in_period(d: date) -> bool:
        if d0 and d < datetime.strptime(d0, "%Y-%m-%d").date(): return False
        if d1 and d > datetime.strptime(d1, "%Y-%m-%d").date(): return False
        return True

    data = []
    for di, d, p, c in rows:
        if not in_period(d.date): continue
        if brand and (not p or not p.brand or brand.lower() not in p.brand.lower()): continue
        if country and (not c or not c.country or country.lower() not in c.country.lower()): continue
        data.append({
            "product": f"{p.code if p else ''} - {p.name if p else ''}",
            "brand": p.brand if p else "",
            "client": c.company_name if c else "",
            "country": c.country if c else "",
            "units": di.units or 0,
            "amount": di.amount or 0.0,
        })

    from collections import defaultdict
    agg = defaultdict(lambda: {"UNITS":0, "AMOUNT":0.0})

    def key(row):
        if group=="brand": return row["brand"] or "N/A"
        if group=="client": return row["client"] or "N/A"
        if group=="country": return row["country"] or "N/A"
        return row["product"]

    for r in data:
        k = key(r)
        agg[k]["UNITS"] += r["units"]
        agg[k]["AMOUNT"] += r["amount"]

    buff = io.StringIO(); w = csv.writer(buff, lineterminator="")
    w.writerow(["CHAVE","UNITS","AMOUNT"])
    for k, v in agg.items(): w.writerow([k, v["UNITS"], f"{v['AMOUNT']:.2f}"])
    return StreamingResponse(iter([buff.getvalue()]), media_type="text/csv")


@web.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request,
                 d0: Optional[str] = None, d1: Optional[str] = None,
                 brand: Optional[str] = None, country: Optional[str] = None, client: Optional[str] = None,
                 doc_type: Optional[str] = None, group: str = "product", mode: str = "summary",
                 user: User = Depends(require_login), session: Session = Depends(get_session)):
    from collections import defaultdict
    q = select(DocumentItem, Document, Product, Client).join(Document, DocumentItem.document_id==Document.id)
    q = q.join(Product, DocumentItem.product_id==Product.id, isouter=True)
    q = q.join(Client, Document.consignee_id==Client.id, isouter=True)
    rows = session.exec(q).all()
    def in_period(d: date) -> bool:
        if d0 and d < datetime.strptime(d0, "%Y-%m-%d").date(): return False
        if d1 and d > datetime.strptime(d1, "%Y-%m-%d").date(): return False
        return True
    data = []
    for di, d, p, c in rows:
        if not in_period(d.date): continue
        if brand and (not p or not p.brand or brand.lower() not in (p.brand or '').lower()): continue
        if country and (not c or not c.country or country.lower() not in (c.country or '').lower()): continue
        if client and (not c or client.lower() not in (c.company_name or '').lower()): continue
        if doc_type and d.doc_type != doc_type: continue
        calc = calc_packing_for_item(session, di)
        data.append({
            'DOC_ID': d.id, 'DOC_TYPE': d.doc_type, 'DOC_NUMBER': d.number or '', 'DOC_DATE': d.date.isoformat(),
            'INCOTERM': d.incoterm, 'CURRENCY': d.currency, 'EXCHANGE_RATE': f"{d.exchange_rate:.4f}" if d.exchange_rate else '',
            'PRICE_LIST': session.get(PriceList, d.price_list_id).name if d.price_list_id else '',
            'PAYER': session.get(Client, d.payer_id).company_name if d.payer_id else '',
            'CONSIGNEE': c.company_name if c else '', 'COUNTRY': c.country if c else '',
            'AIRPORT_LOADING': (session.get(Location, d.airport_loading_id).code if d.airport_loading_id else ''),
            'AIRPORT_DISCHARGE': (session.get(Location, d.airport_discharge_id).code if d.airport_discharge_id else ''),
            'AWB': d.awb or '', 'DUE': d.due or '', 'ORDER_NO': d.order_no or '', 'DANFE_NO': d.danfe_no or '', 'SHIPMENT_NO': d.shipment_no or '', 'BROKER': d.broker or '', 'SALES_EXEC': d.sales_exec or '',
            'LINE_NO': di.line_no, 'PRODUCT_CODE': p.code if p else '', 'PRODUCT_NAME': p.name if p else '', 'BRAND': p.brand if p else '', 'CATEGORY': p.category if p else '', 'FORMAT': p.format if p else '',
            'HS_CODE': di.hs_code or '', 'UNITS': di.units or 0, 'UNIT_PRICE': f"{di.unit_price:.2f}", 'AMOUNT': f"{di.amount:.2f}", 'IS_BONUS': 1 if di.is_bonus else 0,
            'PKG_CODE': (calc['pkg_code'] if calc else ''), 'BOXES': (calc['boxes'] if calc and calc['boxes'] is not None else ''), 'M3_PER_BOX': (f"{calc['m3_box']:.3f}" if calc else ''), 'M3_TOTAL': (f"{calc['total_m3']:.3f}" if calc else ''),
            'NET_UNIT_KG': (f"{calc['net_unit']:.3f}" if calc else ''), 'NET_TOTAL_KG': (f"{calc['peso_liq_total']:.2f}" if calc else ''), 'GROSS_BOX_KG': (f"{calc['gross_box']:.2f}" if calc else ''), 'GROSS_TOTAL_KG': (f"{calc['peso_bruto_total']:.2f}" if calc else ''),
        })
    if mode == 'detailed':
        headers = ['DOC_ID','DOC_TYPE','DOC_NUMBER','DOC_DATE','INCOTERM','CURRENCY','EXCHANGE_RATE','PRICE_LIST','PAYER','CONSIGNEE','COUNTRY','AIRPORT_LOADING','AIRPORT_DISCHARGE','AWB','DUE','ORDER_NO','DANFE_NO','SHIPMENT_NO','BROKER','SALES_EXEC','LINE_NO','PRODUCT_CODE','PRODUCT_NAME','BRAND','CATEGORY','FORMAT','HS_CODE','UNITS','UNIT_PRICE','AMOUNT','IS_BONUS','PKG_CODE','BOXES','M3_PER_BOX','M3_TOTAL','NET_UNIT_KG','NET_TOTAL_KG','GROSS_BOX_KG','GROSS_TOTAL_KG']
        data.sort(key=lambda r: (r['DOC_DATE'], r['DOC_ID'], r['LINE_NO'])); data.reverse()
        return env.get_template('reports.html').render(headers=headers, rows=data, mode=mode,
            d0=d0, d1=d1, brand=brand, country=country, client=client, doc_type=doc_type, group=group)
    # Summary
    from collections import defaultdict
    agg = defaultdict(lambda: {'UNITS':0, 'AMOUNT':0.0})
    def key(row):
        if group=='brand': return row['BRAND'] or 'N/A'
        if group=='client': return row['CONSIGNEE'] or 'N/A'
        if group=='country': return row['COUNTRY'] or 'N/A'
        return f"{row['PRODUCT_CODE']} - {row['PRODUCT_NAME']}" if row['PRODUCT_CODE'] or row['PRODUCT_NAME'] else 'N/A'
    for r in data:
        k = key(r)
        units = int(r['UNITS']) if isinstance(r['UNITS'], int) else int(r['UNITS'] or 0)
        amount = float(r['AMOUNT']) if isinstance(r['AMOUNT'], (int,float)) else float((r['AMOUNT'] or '0').replace(',',''))
        if r['IS_BONUS']:
            agg[k]['UNITS'] += units
        else:
            agg[k]['UNITS'] += units
            agg[k]['AMOUNT'] += amount
    headers = ['CHAVE','UNITS','AMOUNT']
    table = [{'CHAVE': k, **v} for k,v in agg.items()]
    return env.get_template('reports.html').render(headers=headers, rows=table, mode=mode,
        d0=d0, d1=d1, brand=brand, country=country, client=client, doc_type=doc_type, group=group)

@web.get('/reports.csv')
def reports_csv(d0: Optional[str] = None, d1: Optional[str] = None,
                brand: Optional[str] = None, country: Optional[str] = None, client: Optional[str] = None,
                doc_type: Optional[str] = None, group: str = 'product', mode: str = 'summary',
                user: User = Depends(require_login), session: Session = Depends(get_session)):
    import io, csv
    q = select(DocumentItem, Document, Product, Client).join(Document, DocumentItem.document_id==Document.id)
    q = q.join(Product, DocumentItem.product_id==Product.id, isouter=True)
    q = q.join(Client, Document.consignee_id==Client.id, isouter=True)
    rows = session.exec(q).all()
    def in_period(d: date) -> bool:
        if d0 and d < datetime.strptime(d0, '%Y-%m-%d').date(): return False
        if d1 and d > datetime.strptime(d1, '%Y-%m-%d').date(): return False
        return True
    data = []
    for di, d, p, c in rows:
        if not in_period(d.date): continue
        if brand and (not p or not p.brand or brand.lower() not in (p.brand or '').lower()): continue
        if country and (not c or not c.country or country.lower() not in (c.country or '').lower()): continue
        if client and (not c or client.lower() not in (c.company_name or '').lower()): continue
        if doc_type and d.doc_type != doc_type: continue
        calc = calc_packing_for_item(session, di)
        data.append({
            'DOC_ID': d.id, 'DOC_TYPE': d.doc_type, 'DOC_NUMBER': d.number or '', 'DOC_DATE': d.date.isoformat(),
            'INCOTERM': d.incoterm, 'CURRENCY': d.currency, 'EXCHANGE_RATE': f"{d.exchange_rate:.4f}" if d.exchange_rate else '',
            'PRICE_LIST': session.get(PriceList, d.price_list_id).name if d.price_list_id else '',
            'PAYER': session.get(Client, d.payer_id).company_name if d.payer_id else '',
            'CONSIGNEE': c.company_name if c else '', 'COUNTRY': c.country if c else '',
            'AIRPORT_LOADING': (session.get(Location, d.airport_loading_id).code if d.airport_loading_id else ''),
            'AIRPORT_DISCHARGE': (session.get(Location, d.airport_discharge_id).code if d.airport_discharge_id else ''),
            'AWB': d.awb or '', 'DUE': d.due or '', 'ORDER_NO': d.order_no or '', 'DANFE_NO': d.danfe_no or '', 'SHIPMENT_NO': d.shipment_no or '', 'BROKER': d.broker or '', 'SALES_EXEC': d.sales_exec or '',
            'LINE_NO': di.line_no, 'PRODUCT_CODE': p.code if p else '', 'PRODUCT_NAME': p.name if p else '', 'BRAND': p.brand if p else '', 'CATEGORY': p.category if p else '', 'FORMAT': p.format if p else '',
            'HS_CODE': di.hs_code or '', 'UNITS': di.units or 0, 'UNIT_PRICE': f"{di.unit_price:.2f}", 'AMOUNT': f"{di.amount:.2f}", 'IS_BONUS': 1 if di.is_bonus else 0,
            'PKG_CODE': (calc['pkg_code'] if calc else ''), 'BOXES': (calc['boxes'] if calc and calc['boxes'] is not None else ''), 'M3_PER_BOX': (f"{calc['m3_box']:.3f}" if calc else ''), 'M3_TOTAL': (f"{calc['total_m3']:.3f}" if calc else ''),
            'NET_UNIT_KG': (f"{calc['net_unit']:.3f}" if calc else ''), 'NET_TOTAL_KG': (f"{calc['peso_liq_total']:.2f}" if calc else ''), 'GROSS_BOX_KG': (f"{calc['gross_box']:.2f}" if calc else ''), 'GROSS_TOTAL_KG': (f"{calc['peso_bruto_total']:.2f}" if calc else ''),
        })
    if mode == 'detailed':
        headers = ['DOC_ID','DOC_TYPE','DOC_NUMBER','DOC_DATE','INCOTERM','CURRENCY','EXCHANGE_RATE','PRICE_LIST','PAYER','CONSIGNEE','COUNTRY','AIRPORT_LOADING','AIRPORT_DISCHARGE','AWB','DUE','ORDER_NO','DANFE_NO','SHIPMENT_NO','BROKER','SALES_EXEC','LINE_NO','PRODUCT_CODE','PRODUCT_NAME','BRAND','CATEGORY','FORMAT','HS_CODE','UNITS','UNIT_PRICE','AMOUNT','IS_BONUS','PKG_CODE','BOXES','M3_PER_BOX','M3_TOTAL','NET_UNIT_KG','NET_TOTAL_KG','GROSS_BOX_KG','GROSS_TOTAL_KG']
        buff = io.StringIO(); w = csv.writer(buff, lineterminator='')
        w.writerow(headers)
        for r in data:
            w.writerow([r.get(h,'') for h in headers])
        return StreamingResponse(iter([buff.getvalue()]), media_type='text/csv')
    headers = ['CHAVE','UNITS','AMOUNT']
    from collections import defaultdict
    agg = defaultdict(lambda: {'UNITS':0, 'AMOUNT':0.0})
    def key(row):
        if group=='brand': return row['BRAND'] or 'N/A'
        if group=='client': return row['CONSIGNEE'] or 'N/A'
        if group=='country': return row['COUNTRY'] or 'N/A'
        return f"{row['PRODUCT_CODE']} - {row['PRODUCT_NAME']}" if row['PRODUCT_CODE'] or row['PRODUCT_NAME'] else 'N/A'
    for r in data:
        units = r['UNITS']
        amount = float((r['AMOUNT'] or '0').replace(',','')) if isinstance(r['AMOUNT'], str) else float(r['AMOUNT'])
        k = key(r)
        if r['IS_BONUS']:
            agg[k]['UNITS'] += units
        else:
            agg[k]['UNITS'] += units
            agg[k]['AMOUNT'] += amount
    buff = io.StringIO(); w = csv.writer(buff, lineterminator='')
    w.writerow(headers)
    for k, v in agg.items(): w.writerow([k, v['UNITS'], f"{v['AMOUNT']:.2f}"])
    return StreamingResponse(iter([buff.getvalue()]), media_type='text/csv')

@web.get('/reports.xlsx')
def reports_xlsx(d0: Optional[str] = None, d1: Optional[str] = None,
                 brand: Optional[str] = None, country: Optional[str] = None, client: Optional[str] = None,
                 doc_type: Optional[str] = None, group: str = 'product', mode: str = 'summary',
                 user: User = Depends(require_login), session: Session = Depends(get_session)):
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    import io
    q = select(DocumentItem, Document, Product, Client).join(Document, DocumentItem.document_id==Document.id)
    q = q.join(Product, DocumentItem.product_id==Product.id, isouter=True)
    q = q.join(Client, Document.consignee_id==Client.id, isouter=True)
    rows = session.exec(q).all()
    def in_period(d: date) -> bool:
        if d0 and d < datetime.strptime(d0, '%Y-%m-%d').date(): return False
        if d1 and d > datetime.strptime(d1, '%Y-%m-%d').date(): return False
        return True
    data = []
    for di, d, p, c in rows:
        if not in_period(d.date): continue
        if brand and (not p or not p.brand or brand.lower() not in (p.brand or '').lower()): continue
        if country and (not c or not c.country or country.lower() not in (c.country or '').lower()): continue
        if client and (not c or client.lower() not in (c.company_name or '').lower()): continue
        if doc_type and d.doc_type != doc_type: continue
        calc = calc_packing_for_item(session, di)
        data.append({
            'DOC_ID': d.id, 'DOC_TYPE': d.doc_type, 'DOC_NUMBER': d.number or '', 'DOC_DATE': d.date.isoformat(),
            'INCOTERM': d.incoterm, 'CURRENCY': d.currency, 'EXCHANGE_RATE': f"{d.exchange_rate:.4f}" if d.exchange_rate else '',
            'PRICE_LIST': session.get(PriceList, d.price_list_id).name if d.price_list_id else '',
            'PAYER': session.get(Client, d.payer_id).company_name if d.payer_id else '',
            'CONSIGNEE': c.company_name if c else '', 'COUNTRY': c.country if c else '',
            'AIRPORT_LOADING': (session.get(Location, d.airport_loading_id).code if d.airport_loading_id else ''),
            'AIRPORT_DISCHARGE': (session.get(Location, d.airport_discharge_id).code if d.airport_discharge_id else ''),
            'AWB': d.awb or '', 'DUE': d.due or '', 'ORDER_NO': d.order_no or '', 'DANFE_NO': d.danfe_no or '', 'SHIPMENT_NO': d.shipment_no or '', 'BROKER': d.broker or '', 'SALES_EXEC': d.sales_exec or '',
            'LINE_NO': di.line_no, 'PRODUCT_CODE': p.code if p else '', 'PRODUCT_NAME': p.name if p else '', 'BRAND': p.brand if p else '', 'CATEGORY': p.category if p else '', 'FORMAT': p.format if p else '',
            'HS_CODE': di.hs_code or '', 'UNITS': di.units or 0, 'UNIT_PRICE': f"{di.unit_price:.2f}", 'AMOUNT': f"{di.amount:.2f}", 'IS_BONUS': 1 if di.is_bonus else 0,
            'PKG_CODE': (calc['pkg_code'] if calc else ''), 'BOXES': (calc['boxes'] if calc and calc['boxes'] is not None else ''), 'M3_PER_BOX': (f"{calc['m3_box']:.3f}" if calc else ''), 'M3_TOTAL': (f"{calc['total_m3']:.3f}" if calc else ''),
            'NET_UNIT_KG': (f"{calc['net_unit']:.3f}" if calc else ''), 'NET_TOTAL_KG': (f"{calc['peso_liq_total']:.2f}" if calc else ''), 'GROSS_BOX_KG': (f"{calc['gross_box']:.2f}" if calc else ''), 'GROSS_TOTAL_KG': (f"{calc['peso_bruto_total']:.2f}" if calc else ''),
        })
    if mode == 'summary':
        headers = ['CHAVE','UNITS','AMOUNT']
        from collections import defaultdict
        agg = defaultdict(lambda: {'UNITS':0, 'AMOUNT':0.0})
        def key(row):
            if group=='brand': return row['BRAND'] or 'N/A'
            if group=='client': return row['CONSIGNEE'] or 'N/A'
            if group=='country': return row['COUNTRY'] or 'N/A'
            return f"{row['PRODUCT_CODE']} - {row['PRODUCT_NAME']}" if row['PRODUCT_CODE'] or row['PRODUCT_NAME'] else 'N/A'
        for r in data:
            k = key(r)
            units = r['UNITS']
            amount = float((r['AMOUNT'] or '0').replace(',','')) if isinstance(r['AMOUNT'], str) else float(r['AMOUNT'])
            if r['IS_BONUS']:
                agg[k]['UNITS'] += units
            else:
                agg[k]['UNITS'] += units
                agg[k]['AMOUNT'] += amount
        rows_out = [{'CHAVE': k, **v} for k,v in agg.items()]
    else:
        headers = ['DOC_ID','DOC_TYPE','DOC_NUMBER','DOC_DATE','INCOTERM','CURRENCY','EXCHANGE_RATE','PRICE_LIST','PAYER','CONSIGNEE','COUNTRY','AIRPORT_LOADING','AIRPORT_DISCHARGE','AWB','DUE','ORDER_NO','DANFE_NO','SHIPMENT_NO','BROKER','SALES_EXEC','LINE_NO','PRODUCT_CODE','PRODUCT_NAME','BRAND','CATEGORY','FORMAT','HS_CODE','UNITS','UNIT_PRICE','AMOUNT','IS_BONUS','PKG_CODE','BOXES','M3_PER_BOX','M3_TOTAL','NET_UNIT_KG','NET_TOTAL_KG','GROSS_BOX_KG','GROSS_TOTAL_KG']
        rows_out = data
    wb = Workbook(); ws = wb.active
    ws.title = 'Relatório'
    ws.append(headers)
    for r in rows_out:
        ws.append([r.get(h,'') for h in headers])
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(12, min(32, len(h)+2))
    bio = io.BytesIO(); wb.save(bio); bio.seek(0)
    return StreamingResponse(iter([bio.getvalue()]), media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={'Content-Disposition': 'attachment; filename="reports.xlsx"'})

app.include_router(web)

# ==========================
# Seed
# ==========================

def seed_basic():
    with Session(engine) as session:
        # Admin
        if not session.exec(select(User)).first():
            admin = User(email="admin@local", name="Admin", password_hash=bcrypt.hash("admin123"), is_admin=True)
            session.add(admin)
        # Banks
        if not session.exec(select(Bank).where(Bank.currency==Currency.USD)).first():
            session.add(Bank(currency=Currency.USD,
                             intermediary_bank="BANK OF AMERICA", intermediary_swift="BOFAUS3N",
                             beneficiary_bank="BANCO RENDIMENTO S/A.", beneficiary_swift="RENDBRSP",
                             iban="BR2768900810000025728700004G1", details_charge="OUR"))
        if not session.exec(select(Bank).where(Bank.currency==Currency.EUR)).first():
            session.add(Bank(currency=Currency.EUR,
                             intermediary_bank="COMMERZBANK A. G.", intermediary_swift="COBADEFF",
                             beneficiary_bank="BANCO RENDIMENTO S/A.", beneficiary_swift="RENDBRSP",
                             iban="", details_charge="OUR"))
        if not session.exec(select(Bank).where(Bank.currency==Currency.BRL)).first():
            session.add(Bank(currency=Currency.BRL,
                             intermediary_bank=None, intermediary_swift=None,
                             beneficiary_bank="BANCO RENDIMENTO S/A.", beneficiary_swift="RENDBRSP",
                             iban="", details_charge="OUR"))
        # Locations
        def up_loc(kind, code, name):
            if not session.exec(select(Location).where(Location.kind==kind, Location.code==code)).first():
                session.add(Location(kind=kind, code=code, name=name))
        up_loc("AIRPORT", "GRU", "Guarulhos"); up_loc("AIRPORT", "VCP", "Viracopos"); up_loc("PORT", "SPA", "Port of Santos")
        # Clients sample
        if not session.exec(select(Client)).first():
            session.add_all([
                Client(role="PAYER", company_name="COMPANY NAME", address1="ADDRESS 1", city="São Paulo", state="SP", country="Brazil", contact_person="CONTACT", email="payer@example.com"),
                Client(role="CONSIGNEE", company_name="COMPANY NAME", address1="ADDRESS 1", city="Lisboa", state="", country="Portugal", contact_person="CONTACT", email="consignee@example.com"),
            ])
        # Packaging + Product sample
        if not session.exec(select(Packaging)).first():
            cx = Packaging(code="CX 02", length_m=0.423, width_m=0.363, height_m=0.227, units_per_box=36, gross_weight_per_box_kg=12.0)
            session.add(cx); session.commit(); session.refresh(cx)
            p = Product(code="272", name="20 IN 1 FLUID BB CREAM 300ML (0272)", ncm="33051000", hs_code="330510", packaging_id=cx.id, format="300ML", brand="AMITYS", net_weight_per_unit_kg=0.30)
            session.add(p)
        # Price list sample
        if not session.exec(select(PriceList)).first():
            session.add(PriceList(name="DEFAULT USD", currency=Currency.USD, description="Tabela padrão"))
        session.commit()

# ==========================
# CLI
# ==========================
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Phyto ERP Admin v1.4 (arquivo único) - FIX")
    parser.add_argument("--init-admin", action="store_true", help="Cria DB e sementes iniciais (admin: admin@local / admin123)")
    args = parser.parse_args()
    init_db()
    if args.init_admin:
        seed_basic(); print("✅ Banco inicializado e admin criado.")
    else:
        print("Banco pronto. Inicie com: uvicorn phyto_export_system_v1_4_fix:app --reload")
"""
Fichly — plataforma para criar fichas de inscrição.

A pessoa preenche o formulário (dados do projeto, locais e turmas) e a Fichly
gera sozinha a ficha pública de inscrição, sempre no mesmo modelo, mudando só
as informações e a paleta de cores. As fichas podem ser editadas depois.

Deploy no Render:  gunicorn app:app   (ou  python app.py)
"""
import colorsys
import csv
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
import traceback
import unicodedata
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, session, stream_with_context, url_for)
from flask_sqlalchemy import SQLAlchemy
from markupsafe import Markup, escape
from sqlalchemy import event, Integer, String, and_, case, tuple_, union, cast, func, inspect, literal, or_, select, text, union_all
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# ══════════════════════════════════════════════════════════════════════════════
# CONFIGURAÇÃO
# ══════════════════════════════════════════════════════════════════════════════
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("FICHLY_TZ", "America/Sao_Paulo"))
except Exception:  # pragma: no cover
    TZ = timezone(timedelta(hours=-3))


def agora():
    """Data/hora local (sem fuso, para gravar no banco)."""
    return datetime.now(TZ).replace(tzinfo=None)


def _database_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        pasta = os.path.dirname(os.path.abspath(__file__))
        return "sqlite:///" + os.path.join(pasta, "fichly.db")
    # Render/Heroku entregam "postgres://" ou "postgresql://". Fixamos o driver psycopg (v3),
    # que é o mesmo em qualquer versão do SQLAlchemy.
    for prefixo in ("postgres://", "postgresql://"):
        if url.startswith(prefixo):
            url = "postgresql+psycopg://" + url[len(prefixo):]
            break
    return url


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_secret = os.environ.get("FLASK_SECRET_KEY") or os.environ.get("SECRET_KEY")
if not _secret:
    print("[Fichly] AVISO: defina FLASK_SECRET_KEY no Render. Usando chave de desenvolvimento.", flush=True)
    _secret = "fichly-chave-de-desenvolvimento-troque-no-render"

app.config.update(
    SECRET_KEY=_secret,
    SQLALCHEMY_DATABASE_URI=_database_url(),
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    MAX_CONTENT_LENGTH=40 * 1024 * 1024,   # importação de planilhas grandes (logos têm limite próprio)
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
)

db = SQLAlchemy(app)

DEFAULT_COLOR = "#8a0000"      # vermelho do modelo original
MAX_LOGO_MB = 2
LOGO_TIPOS = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml",
}

DEFAULTS = {
    "beneficios": "- 100% Gratuito\n- Certificado de conclusão\n- Material didático incluso",
    "destaque_titulo": "QUALIFICAÇÃO PROFISSIONAL",
    "destaque_texto": ("Amplie suas oportunidades e fortaleça sua entrada no mercado "
                       "de trabalho com capacitação gratuita."),
    "proximos_passos": ("Aguarde nosso contato via WhatsApp\n"
                        "Prepare RG, CPF e comprovante de residência\n"
                        "Compareça no primeiro dia de aula no local indicado\n"
                        "Não se esqueça de levar documento com foto!"),
}

COMO_CONHECEU_OPCOES = ["Facebook", "Instagram", "Whatsapp", "Outros"]
GENEROS = ["Feminino", "Masculino", "Outro", "Prefiro não dizer"]

ALLOWED_EMAIL_PATTERN = re.compile(
    r"^[a-zA-Z0-9_.+-]+@((gmail|hotmail|outlook|yahoo)\.(com|com\.br))$", re.IGNORECASE)
GENERIC_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")
NAME_PATTERN = re.compile(r"[A-Za-zÀ-ÿ '´`^~.-]+")
SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,58}[a-z0-9])$")
VALID_DDDS = {
    "11", "12", "13", "14", "15", "16", "17", "18", "19",
    "21", "22", "24", "27", "28",
    "31", "32", "33", "34", "35", "37", "38",
    "41", "42", "43", "44", "45", "46", "47", "48", "49",
    "51", "53", "54", "55",
    "61", "62", "63", "64", "65", "66", "67", "68", "69",
    "71", "73", "74", "75", "77", "79",
    "81", "82", "83", "84", "85", "86", "87", "88", "89",
    "91", "92", "93", "94", "95", "96", "97", "98", "99",
}

COURSE_EMOJIS = [
    ("inteligência", "🤖"), ("inteligencia", "🤖"), ("social media", "📷"),
    ("marketing", "📱"), ("dança", "💃"), ("danca", "💃"), ("sobrancelha", "💌"),
    ("cílio", "✨"), ("cilio", "✨"), ("unha", "💅"), ("manicure", "💅"),
    ("pedicure", "💅"), ("recepcion", "💼"), ("tranc", "✏️"),
    ("administrativo", "📄"), ("costura", "🧵"), ("logística", "🚚"),
    ("logistica", "🚚"), ("lazer", "⚽"), ("recrea", "⚽"), ("informática", "💻"),
    ("informatica", "💻"), ("cozinha", "🍳"), ("culinária", "🍳"), ("barbeir", "💈"),
    ("corte", "✂️"), ("eletric", "⚡"), ("idoso", "👵"), ("portaria", "🔑"),
    ("porteiro", "🔑"),
]
BADGE_EMOJIS = ["✨", "🏆", "🎓", "📚"]


def chave_curso(nome):
    return re.sub(r"\s+", " ", (nome or "").strip().lower())


def emoji_do_curso(nome, escolhidos=None):
    if escolhidos and escolhidos.get(chave_curso(nome)):
        return escolhidos[chave_curso(nome)]
    baixo = (nome or "").lower()
    for chave, emoji in COURSE_EMOJIS:
        if chave in baixo:
            return emoji
    return "🎓"


# ══════════════════════════════════════════════════════════════════════════════
# MODELOS
# ══════════════════════════════════════════════════════════════════════════════
# Conta Google principal: só ela entra direto e é ela quem aprova as outras contas.
EMAIL_ADMIN = os.environ.get("FICHLY_ADMIN_EMAIL", "systemifp0909@gmail.com").strip().lower()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
# Login antigo por e-mail/senha: desligado. Só existe para os testes automáticos locais.
LOGIN_SENHA_TESTE = os.environ.get("FICHLY_TESTE_LOGIN") == "1" and not os.environ.get("RENDER")


class Usuario(db.Model):
    __tablename__ = "usuarios"
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), unique=True, index=True, nullable=False)
    senha_hash = db.Column(db.String(255), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora)
    status = db.Column(db.String(12))            # pendente · aprovado · bloqueado (vazio = conta antiga → pendente)
    google_sub = db.Column(db.String(64), unique=True)
    foto = db.Column(db.String(500))
    ultimo_acesso = db.Column(db.DateTime)
    aprovado_em = db.Column(db.DateTime)
    fichas = db.relationship("Ficha", backref="usuario", lazy="dynamic",
                             cascade="all, delete-orphan")

    @property
    def admin(self):
        return (self.email or "").lower() == EMAIL_ADMIN

    @property
    def aprovado(self):
        return self.admin or self.status == "aprovado"


class Projeto(db.Model):
    """Projetos (EDUTHREE, FORTALEZA, MOVIMENTA...). Compartilhados por toda a equipe.
    Podem ser adicionados, nunca excluídos."""
    __tablename__ = "projetos"
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(80), unique=True, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora)
    criado_por = db.Column(db.String(120))
    token_solicitacao = db.Column(db.String(40), unique=True)   # link p/ pessoas de fora pedirem ficha
    token_criado_por = db.Column(db.Integer)                     # usuário que gerou o link
    meta_matriculas = db.Column(db.Integer)                      # meta (aba Conferências)
    vagas_cursos_json = db.Column(db.Text)                       # {"CURSO": vagas} — sobrepõe a soma das turmas
    obs_extras_json = db.Column(db.Text)                         # observações criadas pela equipe
    cor_dashboard = db.Column(db.String(7))                      # cor do Dashboard do projeto
    backup_planilha_id = db.Column(db.String(120))               # planilha que recebe a cópia das FILTRADAS
    backup_ativo = db.Column(db.Boolean)
    backup_em = db.Column(db.DateTime)                           # último envio que deu certo
    backup_linhas = db.Column(db.Integer)
    backup_erro = db.Column(db.Text)
    backup_reservado_em = db.Column(db.DateTime)                 # trava: só 1 processo envia por vez
    api_token = db.Column(db.String(48), unique=True)            # endpoint p/ receber leads de fora
    api_mapa_json = db.Column(db.Text)                           # {"coluna": "nome na planilha externa"}
    api_ultimo_em = db.Column(db.DateTime)                       # último recebimento
    api_total = db.Column(db.Integer)                            # quantos já chegaram pelo endpoint

    @property
    def api_mapa(self):
        try:
            m = json.loads(self.api_mapa_json or "{}")
            return {k: v for k, v in m.items() if isinstance(v, str)}
        except ValueError:
            return {}

    @property
    def obs_extras(self):
        try:
            return [o for o in json.loads(self.obs_extras_json or "[]") if isinstance(o, str)]
        except ValueError:
            return []

    @property
    def obs_opcoes(self):
        """Lista da coluna OBS: as da planilha + as que a equipe adicionou."""
        return OBS_OPCOES + [o for o in self.obs_extras if o not in OBS_OPCOES]

    @property
    def vagas_cursos(self):
        try:
            return json.loads(self.vagas_cursos_json or "{}")
        except ValueError:
            return {}


class Importacao(db.Model):
    """Importação de planilha rodando em segundo plano (para não estourar o tempo do servidor)."""
    __tablename__ = "importacoes"
    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, index=True)
    nome = db.Column(db.String(160))
    status = db.Column(db.String(12), default="lendo")    # lendo · gravando · pronto · erro
    total = db.Column(db.Integer, default=0)
    feitas = db.Column(db.Integer, default=0)
    recebidos = db.Column(db.Integer, default=0)
    ja_existiam = db.Column(db.Integer, default=0)
    com_erro = db.Column(db.Integer, default=0)
    erros_json = db.Column(db.Text)
    mensagem = db.Column(db.Text)
    criado_em = db.Column(db.DateTime, default=agora)
    atualizado_em = db.Column(db.DateTime, default=agora)


class Compartilhamento(db.Model):
    """Link que dá acesso ao Controle de leads de UM projeto, para quem não tem login."""
    __tablename__ = "compartilhamentos"
    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, db.ForeignKey("projetos.id"), index=True, nullable=False)
    token = db.Column(db.String(40), unique=True, index=True, nullable=False)
    nome = db.Column(db.String(120), nullable=False)          # para quem é o link
    permissao = db.Column(db.String(10), default="ver")       # "ver" ou "editar"
    ativo = db.Column(db.Boolean, default=True)
    criado_por = db.Column(db.String(120))
    criado_em = db.Column(db.DateTime, default=agora)
    ultimo_acesso = db.Column(db.DateTime)
    publico = db.Column(db.Boolean, default=False)   # "Qualquer pessoa com o link pode ver"
    projeto = db.relationship("Projeto", backref=db.backref("compartilhamentos", lazy="dynamic"))


class Ficha(db.Model):
    __tablename__ = "fichas"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), index=True, nullable=False)
    projeto_id = db.Column(db.Integer, db.ForeignKey("projetos.id"), index=True)
    projeto = db.relationship("Projeto", backref=db.backref("fichas", lazy="dynamic"))
    status_aprovacao = db.Column(db.String(20))   # None/"aprovada" = publicada; "pendente" = aguardando revisão
    solicitante_nome = db.Column(db.String(120))
    solicitante_contato = db.Column(db.String(160))

    @property
    def pendente(self):
        return self.status_aprovacao == "pendente"
    slug = db.Column(db.String(80), unique=True, index=True, nullable=False)

    nome_projeto = db.Column(db.String(120), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    subtitulo = db.Column(db.Text, default="")
    beneficios = db.Column(db.Text, default="")
    destaque_titulo = db.Column(db.String(120), default="")
    destaque_texto = db.Column(db.Text, default="")
    proximos_passos = db.Column(db.Text, default="")
    cor = db.Column(db.String(7), default=DEFAULT_COLOR)
    pixel_meta_id = db.Column(db.String(20))      # só o número do Pixel da Meta (a Fichly monta o código)
    pixel_codigo = db.Column(db.Text)             # pixel de rastreamento (Meta, Google, TikTok...) — só no editar

    idade_minima = db.Column(db.Integer, default=16)
    restringir_email = db.Column(db.Boolean, default=False)
    inscricoes_abertas = db.Column(db.Boolean, default=True)
    planilha_id = db.Column(db.String(200))
    gid_dashboard = db.Column(db.String(20))
    gid_leads = db.Column(db.String(20))

    locais_json = db.Column(db.Text, default="[]")
    turmas_json = db.Column(db.Text, default="[]")
    dominio = db.Column(db.String(253), unique=True)   # domínio próprio (ex.: inscricoes.meusite.com.br) — só no editar
    emojis_json = db.Column(db.Text)              # {"curso (minúsculo)": "💅"} — emoji escolhido p/ cada curso

    logo1 = db.Column(db.LargeBinary)
    logo1_mime = db.Column(db.String(60))
    logo1_nome = db.Column(db.String(160))
    logo2 = db.Column(db.LargeBinary)
    logo2_mime = db.Column(db.String(60))
    logo2_nome = db.Column(db.String(160))

    criado_em = db.Column(db.DateTime, default=agora)
    atualizado_em = db.Column(db.DateTime, default=agora, onupdate=agora)

    inscricoes = db.relationship("Inscricao", backref="ficha", lazy="dynamic",
                                 cascade="all, delete-orphan")

    @property
    def locais(self):
        try:
            return json.loads(self.locais_json or "[]")
        except ValueError:
            return []

    @locais.setter
    def locais(self, valor):
        self.locais_json = json.dumps(valor, ensure_ascii=False)

    @property
    def emojis(self):
        try:
            m = json.loads(self.emojis_json or "{}")
            return {k: v for k, v in m.items() if isinstance(v, str) and v}
        except ValueError:
            return {}

    @property
    def turmas(self):
        try:
            return json.loads(self.turmas_json or "[]")
        except ValueError:
            return []

    @turmas.setter
    def turmas(self, valor):
        self.turmas_json = json.dumps(valor, ensure_ascii=False)

    @property
    def titulo_limpo(self):
        return (self.titulo or "").replace("*", "")


class Inscricao(db.Model):
    __tablename__ = "inscricoes"
    id = db.Column(db.Integer, primary_key=True)
    ficha_id = db.Column(db.Integer, db.ForeignKey("fichas.id"), index=True)   # vazio = veio pelo endpoint
    origem = db.Column(db.String(20))             # None = ficha · "endpoint" = planilha/sistema externo
    turma_uid = db.Column(db.String(32), index=True)
    protocolo = db.Column(db.String(40), unique=True, nullable=False)

    nome = db.Column(db.String(120))
    genero = db.Column(db.String(40))
    cpf = db.Column(db.String(11), index=True)
    nascimento = db.Column(db.String(10))
    telefone = db.Column(db.String(11))
    email = db.Column(db.String(160))
    cep = db.Column(db.String(9))
    bairro = db.Column(db.String(80))

    curso = db.Column(db.String(200))
    local = db.Column(db.String(300))
    turma = db.Column(db.String(300))
    dias_aula = db.Column(db.String(120))
    horario = db.Column(db.String(80))
    data_inicio = db.Column(db.String(10))
    encerramento = db.Column(db.String(10))
    endereco_curso = db.Column(db.Text)
    como_conheceu = db.Column(db.String(255))
    planilha_status = db.Column(db.String(10))   # None, "ok" ou "erro"
    status = db.Column(db.String(20), default="novo")
    observacao = db.Column(db.Text)
    status_em = db.Column(db.DateTime)
    # Controle igual à aba 👤MATRÍCULAS da planilha
    obs = db.Column(db.String(60))                 # lista: ERRO! - CPF, SEM VAGA, TESTE...
    em_turma = db.Column(db.Boolean, default=False)
    mtr = db.Column(db.Boolean, default=False)     # matriculado
    turma_alocada = db.Column(db.String(60))       # ex.: 26/ODMV 07, bolsa
    # Aba 📲PORTAL (AVA)
    ava_login = db.Column(db.String(120))
    ava_senha = db.Column(db.String(120))
    ava_contato = db.Column(db.Boolean, default=False)   # 1º contato
    ava_pit7 = db.Column(db.Boolean, default=False)
    ava_pitv = db.Column(db.Boolean, default=False)
    ava_em = db.Column(db.DateTime)                      # quando o acesso foi gerado
    ava_visualizacao = db.Column(db.Boolean, default=False)   # viu o conteúdo no AVA
    ava_frequencia = db.Column(db.String(20))                 # ex.: 75%
    ava_horas = db.Column(db.String(20))                      # horas EAD cumpridas
    endereco_aluno = db.Column(db.Text)                       # endereço do aluno (planilhas de cadastro)
    # Escala (1 milhão+ de leads): projeto gravado no lead e marca de "primeira inscrição"
    projeto_id = db.Column(db.Integer)
    unico = db.Column(db.Boolean)                        # True = 1ª inscrição deste CPF + curso no projeto

    criado_em = db.Column(db.DateTime, default=agora)


# Colunas adicionadas depois da 1ª versão (create_all não altera tabelas existentes)
PROJETOS_INICIAIS = ["EDUTHREE", "FORTALEZA", "MOVIMENTA"]
STATUS_LEAD = [("novo", "Novo"), ("contatado", "Contatado"), ("confirmado", "Confirmado"),
               ("matriculado", "Matriculado"), ("desistente", "Desistente")]
STATUS_NOMES = dict(STATUS_LEAD)

MIGRACOES = [
    ("fichas", "planilha_id", "VARCHAR(200)"),
    ("fichas", "gid_dashboard", "VARCHAR(20)"),
    ("fichas", "gid_leads", "VARCHAR(20)"),
    ("fichas", "projeto_id", "INTEGER"),
    ("inscricoes", "status", "VARCHAR(20)"),
    ("fichas", "status_aprovacao", "VARCHAR(20)"),
    ("fichas", "solicitante_nome", "VARCHAR(120)"),
    ("fichas", "solicitante_contato", "VARCHAR(160)"),
    ("projetos", "token_solicitacao", "VARCHAR(40)"),
    ("projetos", "token_criado_por", "INTEGER"),
    ("inscricoes", "observacao", "TEXT"),
    ("inscricoes", "status_em", "TIMESTAMP"),
    ("inscricoes", "planilha_status", "VARCHAR(10)"),
    ("inscricoes", "obs", "VARCHAR(60)"),
    ("inscricoes", "em_turma", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "mtr", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "turma_alocada", "VARCHAR(60)"),
    ("inscricoes", "ava_login", "VARCHAR(120)"),
    ("inscricoes", "ava_senha", "VARCHAR(120)"),
    ("inscricoes", "ava_contato", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "ava_pit7", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "ava_pitv", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "ava_em", "TIMESTAMP"),
    ("projetos", "meta_matriculas", "INTEGER"),
    ("compartilhamentos", "publico", "BOOLEAN DEFAULT FALSE"),
    ("projetos", "obs_extras_json", "TEXT"),
    ("projetos", "cor_dashboard", "VARCHAR(7)"),
    ("inscricoes", "projeto_id", "INTEGER"),
    ("inscricoes", "unico", "BOOLEAN"),
    ("projetos", "vagas_cursos_json", "TEXT"),
    ("fichas", "pixel_codigo", "TEXT"),
    ("fichas", "pixel_meta_id", "VARCHAR(20)"),
    ("fichas", "emojis_json", "TEXT"),
    ("fichas", "dominio", "VARCHAR(253)"),
    ("usuarios", "status", "VARCHAR(12)"),
    ("projetos", "backup_planilha_id", "VARCHAR(120)"),
    ("projetos", "backup_ativo", "BOOLEAN"),
    ("projetos", "backup_em", "TIMESTAMP"),
    ("projetos", "backup_linhas", "INTEGER"),
    ("projetos", "backup_erro", "TEXT"),
    ("projetos", "backup_reservado_em", "TIMESTAMP"),
    ("usuarios", "google_sub", "VARCHAR(64)"),
    ("usuarios", "foto", "VARCHAR(500)"),
    ("usuarios", "ultimo_acesso", "TIMESTAMP"),
    ("usuarios", "aprovado_em", "TIMESTAMP"),
    ("projetos", "api_token", "VARCHAR(48)"),
    ("projetos", "api_mapa_json", "TEXT"),
    ("projetos", "api_ultimo_em", "TIMESTAMP"),
    ("projetos", "api_total", "INTEGER"),
    ("inscricoes", "origem", "VARCHAR(20)"),
    ("inscricoes", "ava_visualizacao", "BOOLEAN DEFAULT FALSE"),
    ("inscricoes", "ava_frequencia", "VARCHAR(20)"),
    ("inscricoes", "ava_horas", "VARCHAR(20)"),
    ("inscricoes", "endereco_aluno", "TEXT"),
]

# Lista suspensa da coluna OBS (igual à planilha)
OBS_OPCOES = [
    "ERRO! - CPF", "ERRO! - CEP", "ERRO! - CPF e CEP", "ERRO! - TELEFONE", "ERRO! - REPETIDO",
    "ERRO! IDADE -18", "ERRO! INCOMPLETO", "ERRO! FORA DO RAIO", "-18 - APP", "APP",
    "APP - TELEFONE", "TESTE", "SEM VAGA", "NÃO ESCOLHEU O CURSO", "OPÇÃO CURSO", "EM TURMA",
    "AGUARDANDO TURMA", "ERRO - Inscrição", "Cancelado", "ERRO! RESPONSÁVEL",
    "NÃO TA ESTUDANDO", "ERRO! - CPF DO RESPONSÁVEL", "ERRO! - TELEFONE TITULAR",
    "ERRO! DATA DE NASC - RESPONSÁVEL", "ERRO! - SEM TURMA", "TROCA DE CURSO", "ERRO! IMPORTAÇÃO",
]

# Índices para o Controle de leads ficar rápido com 100 mil+ inscrições
INDICES = [
    ("ix_insc_ficha_criado", "inscricoes", "ficha_id, criado_em"),
    ("ix_insc_ficha_turma_cpf", "inscricoes", "ficha_id, turma_uid, cpf"),
    ("ix_insc_cpf", "inscricoes", "cpf"),
    ("ix_insc_telefone", "inscricoes", "telefone"),
    ("ix_insc_status", "inscricoes", "status"),
    ("ix_insc_curso", "inscricoes", "curso"),
    ("ix_insc_criado", "inscricoes", "criado_em"),
    ("ix_fichas_projeto", "fichas", "projeto_id"),
    ("ix_insc_cpf_curso", "inscricoes", "cpf, curso"),
    ("ix_insc_obs", "inscricoes", "obs"),
    ("ix_insc_turma_alocada", "inscricoes", "turma_alocada"),
    ("ix_insc_proj_unico_criado", "inscricoes", "projeto_id, unico, criado_em"),
    ("ix_insc_proj_criado", "inscricoes", "projeto_id, criado_em"),
    ("ix_insc_proj_cpf_curso", "inscricoes", "projeto_id, cpf, curso"),
    ("ix_insc_proj_tel", "inscricoes", "projeto_id, telefone"),
    ("ix_insc_proj_mtr_tel", "inscricoes", "projeto_id, mtr, telefone"),
]


def _executar_sem_falhar(sql, aviso=None):
    """Roda um comando de estrutura; se outro processo já fez, ignora o erro."""
    try:
        with db.engine.begin() as conn:
            conn.execute(text(sql))
        if aviso:
            print(f"[Fichly] {aviso}", flush=True)
    except Exception as exc:  # outro worker criou ao mesmo tempo
        print(f"[Fichly] ignorado ({type(exc).__name__}): {sql[:60]}", flush=True)


with app.app_context():
    try:
        db.create_all()
    except Exception as exc:
        print(f"[Fichly] create_all concorrente ignorado: {type(exc).__name__}", flush=True)
    _insp = inspect(db.engine)
    for _tabela, _coluna, _tipo in MIGRACOES:
        if _coluna not in {c["name"] for c in _insp.get_columns(_tabela)}:
            _executar_sem_falhar(f"ALTER TABLE {_tabela} ADD COLUMN {_coluna} {_tipo}",
                                 f"coluna {_tabela}.{_coluna} criada")
    if db.engine.dialect.name == "postgresql":   # aumenta colunas que ficaram curtas
        _cols = {c["name"]: c for c in inspect(db.engine).get_columns("inscricoes")}
        if getattr(_cols.get("como_conheceu", {}).get("type"), "length", 255) < 255:
            _executar_sem_falhar("ALTER TABLE inscricoes ALTER COLUMN como_conheceu TYPE VARCHAR(255)",
                                 "coluna inscricoes.como_conheceu aumentada para 255")
        if not _cols.get("ficha_id", {}).get("nullable", True):   # leads do endpoint não têm ficha
            _executar_sem_falhar("ALTER TABLE inscricoes ALTER COLUMN ficha_id DROP NOT NULL",
                                 "coluna inscricoes.ficha_id agora aceita vazio (leads do endpoint)")
    _executar_sem_falhar("CREATE UNIQUE INDEX IF NOT EXISTS ix_projetos_api_token ON projetos (api_token)")
    _executar_sem_falhar("CREATE UNIQUE INDEX IF NOT EXISTS ix_fichas_dominio ON fichas (dominio)")
    _executar_sem_falhar("UPDATE inscricoes SET mtr = TRUE WHERE status = 'matriculado' AND (mtr IS NULL OR mtr = FALSE)")
    _executar_sem_falhar("UPDATE inscricoes SET em_turma = FALSE WHERE em_turma IS NULL")
    _executar_sem_falhar("UPDATE inscricoes SET mtr = FALSE WHERE mtr IS NULL")
    for _nome_ix, _tabela, _colunas in INDICES:
        _executar_sem_falhar(f"CREATE INDEX IF NOT EXISTS {_nome_ix} ON {_tabela} ({_colunas})")
    # índice pequeno só com os leads que ainda precisam do cálculo (para achar rápido)
    _executar_sem_falhar("CREATE INDEX IF NOT EXISTS ix_insc_pendente ON inscricoes (ficha_id) "
                         "WHERE unico IS NULL OR projeto_id IS NULL")
    for _nome in PROJETOS_INICIAIS:
        try:
            if not Projeto.query.filter_by(nome=_nome).first():
                db.session.add(Projeto(nome=_nome, criado_por="Fichly"))
                db.session.commit()
        except Exception:
            db.session.rollback()


# ══════════════════════════════════════════════════════════════════════════════
# GOOGLE SHEETS — cada ficha pode mandar as inscrições para uma planilha
# ══════════════════════════════════════════════════════════════════════════════
# Configure no Render UMA destas opções com a chave da conta de serviço do Google:
#   GOOGLE_CREDENTIALS_JSON  = conteúdo do arquivo .json
#   GOOGLE_CREDENTIALS_FILE  = caminho do arquivo (ex.: /etc/secrets/credentials.json)
CABECALHO_PLANILHA = [
    "Data", "Protocolo", "Nome", "Gênero", "CPF", "Nascimento", "Whatsapp", "Email",
    "CEP", "Bairro", "Local do Curso", "Curso", "Turma", "Dias de Aula", "Horário",
    "Data de Início", "Encerramento", "Endereço do Curso", "Como Conheceu",
]
_sheets_lock = threading.Lock()
_sheets_cliente = None
EXECUTOR_PLANILHA = ThreadPoolExecutor(max_workers=4, thread_name_prefix="planilha")


def _credenciais_google():
    bruto = os.environ.get("GOOGLE_CREDENTIALS_JSON", "").strip()
    if not bruto:
        caminho = os.environ.get("GOOGLE_CREDENTIALS_FILE", "").strip()
        if not caminho and os.path.exists("/etc/secrets/credentials.json"):
            caminho = "/etc/secrets/credentials.json"
        if caminho and os.path.exists(caminho):
            with open(caminho, encoding="utf-8") as fh:
                bruto = fh.read()
    if not bruto:
        return None
    try:
        return json.loads(bruto)
    except ValueError:
        print("[Fichly] GOOGLE_CREDENTIALS_JSON inválido.", flush=True)
        return None


def email_conta_servico():
    cred = _credenciais_google()
    return cred.get("client_email") if cred else None


def _cliente_sheets():
    global _sheets_cliente
    with _sheets_lock:
        if _sheets_cliente is None:
            import gspread
            cred = _credenciais_google()
            if not cred:
                raise RuntimeError("Credenciais do Google não configuradas.")
            _sheets_cliente = gspread.service_account_from_dict(cred)
        return _sheets_cliente


def extrair_id_planilha(valor):
    """Aceita o link inteiro da planilha ou só o código."""
    valor = (valor or "").strip()
    if not valor:
        return ""
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", valor)
    if m:
        return m.group(1)
    return valor if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", valor) else None


def extrair_gid(valor):
    """Aceita o link da aba (…#gid=123) ou só o número do gid."""
    valor = (valor or "").strip()
    if not valor:
        return ""
    m = re.search(r"[#?&]gid=(\d+)", valor)
    if m:
        return m.group(1)
    return valor if valor.isdigit() else None


def link_aba(planilha_id, gid):
    if not planilha_id:
        return ""
    base = f"https://docs.google.com/spreadsheets/d/{planilha_id}/edit"
    return f"{base}?gid={gid}#gid={gid}" if gid else base


def aba_leads(planilha_id, gid):
    sh = _cliente_sheets().open_by_key(planilha_id)
    if gid:
        return sh.get_worksheet_by_id(int(gid))
    return sh.sheet1


def testar_planilha(planilha_id, gid=None):
    """Retorna None se a Fichly consegue escrever na planilha, ou a mensagem de erro."""
    if not _credenciais_google():
        return "a integração com Google Sheets ainda não foi configurada no servidor"
    try:
        aba_leads(planilha_id, gid).row_values(1)
        return None
    except Exception as exc:
        nome = type(exc).__name__
        if "PermissionError" in nome or "403" in str(exc):
            return f"sem permissão — compartilhe a planilha com {email_conta_servico()} como Editor"
        if "WorksheetNotFound" in nome:
            return "a aba da Lista de leads não foi encontrada — confira o link/gid da aba"
        if "SpreadsheetNotFound" in nome or "404" in str(exc):
            return "planilha não encontrada — confira o link/código"
        return f"não foi possível acessar a planilha ({nome})"


def linha_planilha(i):
    return [
        i.criado_em.strftime("%d/%m/%Y %H:%M:%S") if i.criado_em else "", i.protocolo,
        i.nome, i.genero, i.cpf, i.nascimento, i.telefone, i.email, i.cep, i.bairro,
        i.local, i.curso, i.turma, i.dias_aula, i.horario, i.data_inicio,
        i.encerramento, i.endereco_curso, i.como_conheceu or "",
    ]


def _enviar_inscricao_planilha(insc_id):
    """Roda em segundo plano: manda uma inscrição para a planilha da ficha."""
    with app.app_context():
        insc = db.session.get(Inscricao, insc_id)
        if not insc or not insc.ficha or not insc.ficha.planilha_id:
            return
        for tentativa in range(1, 4):
            try:
                ws = aba_leads(insc.ficha.planilha_id, insc.ficha.gid_leads)
                if not ws.row_values(1):
                    ws.append_row(CABECALHO_PLANILHA, value_input_option="RAW")
                ws.append_row(linha_planilha(insc), value_input_option="RAW")
                insc.planilha_status = "ok"
                break
            except Exception as exc:
                print(f"[Planilha] {insc.protocolo} tentativa {tentativa}/3: {exc}", flush=True)
                if tentativa == 3:
                    traceback.print_exc()
                    insc.planilha_status = "erro"
                else:
                    time.sleep(2 * tentativa)
        db.session.commit()


def agendar_envio_planilha(insc_id):
    """Desligado: os leads agora são tratados no Controle de leads da Fichly."""
    return None


# ══════════════════════════════════════════════════════════════════════════════
# UTILITÁRIOS
# ══════════════════════════════════════════════════════════════════════════════
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token
app.jinja_env.finalize = lambda v: "" if v is None else v   # nunca mostrar "None" nas telas


CORES_GRAFICO = ["#7a5c00", "#b8860b", "#d4a514", "#e9c349", "#f3db8a", "#5a4300", "#9c7a1e", "#c9a95c", "#ead9a6"]
COR_OUTROS = "#c8c4bb"


def rosca(itens, raio=80, espessura=34, cores=None):
    """Fatias de um gráfico de rosca (SVG) para a lista [(nome, valor, %)]."""
    import math
    tot = sum(v for _, v, _p in itens) or 1
    fatias, ang = [], -math.pi / 2
    r_in = raio - espessura
    for idx, (nome, v, pct) in enumerate(itens):
        lista = cores or CORES_GRAFICO
        cor = COR_OUTROS if nome in ("Outros", "Sem turma", "Não informado") else lista[idx % len(lista)]
        frac = v / tot
        if frac >= 0.9999:   # círculo inteiro
            d = (f"M 0 {-raio} A {raio} {raio} 0 1 1 0 {raio} A {raio} {raio} 0 1 1 0 {-raio} Z "
                 f"M 0 {-r_in} A {r_in} {r_in} 0 1 0 0 {r_in} A {r_in} {r_in} 0 1 0 0 {-r_in} Z")
        else:
            a2 = ang + frac * 2 * math.pi
            grande = 1 if frac > 0.5 else 0
            p = lambda r_, a_: f"{r_ * math.cos(a_):.2f} {r_ * math.sin(a_):.2f}"
            d = (f"M {p(raio, ang)} A {raio} {raio} 0 {grande} 1 {p(raio, a2)} "
                 f"L {p(r_in, a2)} A {r_in} {r_in} 0 {grande} 0 {p(r_in, ang)} Z")
            ang = a2
        fatias.append({"d": d, "cor": cor, "nome": nome, "v": v, "pct": pct})
    return fatias


app.jinja_env.globals["rosca"] = rosca

COR_DASHBOARD_PADRAO = "#c39a00"


CORES_DASHBOARD = [
    ("Dourado", "#c39a00"), ("Laranja", "#d35400"), ("Vermelho", "#c0392b"), ("Vinho", "#8a1538"),
    ("Rosa", "#c2185b"), ("Roxo", "#6c3483"), ("Azul", "#1f5fa8"), ("Azul-marinho", "#1b2a4a"),
    ("Verde-água", "#138d75"), ("Verde", "#1e8449"), ("Marrom", "#7b4a2a"), ("Grafite", "#3d4451"),
]


def paleta_dashboard(cor):
    """Tons do Dashboard a partir de uma cor: faixa, números, barras e fatias dos gráficos."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", cor or ""):
        cor = COR_DASHBOARD_PADRAO
    r, g_, b = (int(cor[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s_ = colorsys.rgb_to_hls(r, g_, b)

    def tom(ll, ss=None):
        rgb = colorsys.hls_to_rgb(h, max(0.04, min(0.97, ll)), s_ if ss is None else ss)
        return "#%02x%02x%02x" % tuple(round(x * 255) for x in rgb)

    l_txt = l   # o número grande precisa ser legível no branco
    while _contraste_com_branco(*(round(x * 255) for x in colorsys.hls_to_rgb(h, l_txt, s_))) < 3.0 and l_txt > 0.1:
        l_txt -= 0.03
    return {
        "cor": cor, "texto": tom(l_txt), "escura": tom(l - 0.14), "clara": tom(l + 0.12),
        "fundo": tom(0.955, min(s_, 0.45)),
        "fatias": [tom(l - 0.20), tom(l - 0.08), tom(l), tom(l + 0.10), tom(l + 0.20),
                   tom(l - 0.28), tom(l - 0.14), tom(l + 0.05), tom(l + 0.27)],
    }


def pizza_rotulada(itens, largura=560, altura=270, raio=92, espessura=None, cores=None):
    """Pizza/rosca em SVG com os nomes em volta, ligados por linhas (estilo Google Sheets).
    itens = [(nome, valor, %)]. espessura=None → pizza cheia."""
    import math
    cx, cy = largura / 2, altura / 2
    r_in = 0 if espessura is None else raio - espessura
    tot = sum(v for _, v, _p in itens) or 1
    fatias, rotulos, ang = [], [], -math.pi / 2
    p = lambda r_, a_: (cx + r_ * math.cos(a_), cy + r_ * math.sin(a_))
    for idx, (nome, v, pct) in enumerate(itens):
        lista = cores or CORES_GRAFICO
        cor = COR_OUTROS if nome in ("Outros", "Sem turma", "Não informado") else lista[idx % len(lista)]
        frac = v / tot
        a2 = ang + frac * 2 * math.pi
        if frac >= 0.9999:
            d = (f"M {cx} {cy - raio} A {raio} {raio} 0 1 1 {cx} {cy + raio} A {raio} {raio} 0 1 1 {cx} {cy - raio} Z")
            if r_in:
                d += f" M {cx} {cy - r_in} A {r_in} {r_in} 0 1 0 {cx} {cy + r_in} A {r_in} {r_in} 0 1 0 {cx} {cy - r_in} Z"
        else:
            g_ = 1 if frac > 0.5 else 0
            (x1, y1), (x2, y2) = p(raio, ang), p(raio, a2)
            if r_in:
                (x3, y3), (x4, y4) = p(r_in, a2), p(r_in, ang)
                d = f"M {x1:.1f} {y1:.1f} A {raio} {raio} 0 {g_} 1 {x2:.1f} {y2:.1f} L {x3:.1f} {y3:.1f} A {r_in} {r_in} 0 {g_} 0 {x4:.1f} {y4:.1f} Z"
            else:
                d = f"M {cx} {cy} L {x1:.1f} {y1:.1f} A {raio} {raio} 0 {g_} 1 {x2:.1f} {y2:.1f} Z"
        meio = (ang + a2) / 2
        dentro = None
        if frac >= 0.06:
            rr = (raio + r_in) / 2 if r_in else raio * 0.62
            dentro = p(rr, meio)
        fatias.append({"d": d, "cor": cor, "nome": nome, "v": v, "pct": pct, "dentro": dentro})
        lado = 1 if math.cos(meio) >= 0 else -1
        rotulos.append({"nome": nome if len(nome) <= 34 else nome[:32] + "…", "pct": pct, "v": v, "lado": lado,
                        "ox": p(raio, meio)[0], "oy": p(raio, meio)[1],
                        "ex": p(raio + 12, meio)[0], "y": p(raio + 12, meio)[1]})
        ang = a2
    # espalha os rótulos de cada lado para não sobrepor
    for lado in (1, -1):
        grupo = sorted([r_ for r_ in rotulos if r_["lado"] == lado], key=lambda r_: r_["y"])
        gap = 30
        for i_, r_ in enumerate(grupo):
            if i_ and r_["y"] < grupo[i_ - 1]["y"] + gap:
                r_["y"] = grupo[i_ - 1]["y"] + gap
        excesso = (grupo[-1]["y"] if grupo else 0) - (altura - 16)
        if excesso > 0:
            for r_ in grupo:
                r_["y"] -= excesso
            for i_ in range(len(grupo) - 2, -1, -1):
                if grupo[i_]["y"] > grupo[i_ + 1]["y"] - gap:
                    grupo[i_]["y"] = grupo[i_ + 1]["y"] - gap
        for r_ in grupo:
            r_["y"] = max(r_["y"], 14)
            r_["tx"] = largura - 6 if lado == 1 else 6
            r_["ancora"] = "end" if lado == 1 else "start"
    return {"fatias": fatias, "rotulos": rotulos, "w": largura, "h": altura}


app.jinja_env.globals["pizza_rotulada"] = pizza_rotulada
app.jinja_env.filters["milhar"] = lambda n: f"{int(n or 0):,}".replace(",", ".")


_DOMINIOS = {}     # cache host → slug
DOMINIO_PLATAFORMA = os.environ.get("FICHLY_DOMINIO", "fichly.org").strip().lower()


@app.before_request
def ir_para_dominio_principal():
    """Quem abre o endereço antigo (…onrender.com) vai para https://fichly.org, com o mesmo caminho.
    O endpoint de leads (/api/) continua aceitando o endereço antigo, para não quebrar planilhas já ligadas."""
    host = (request.host or "").split(":")[0].lower()
    if (DOMINIO_PLATAFORMA and host.endswith(".onrender.com") and request.method in ("GET", "HEAD")
            and not request.path.startswith(("/api/", "/static/"))):
        qs = request.query_string.decode()
        return redirect(f"https://{DOMINIO_PLATAFORMA}{request.path}" + (f"?{qs}" if qs else ""), code=301)
    return None


@app.before_request
def servir_dominio_proprio():
    """Quem abre o domínio próprio de uma ficha cai direto nela. A plataforma (login, painel)
    não abre por esse domínio — só a ficha, as páginas dela, os arquivos e o logo."""
    host = (request.host or "").split(":")[0].lower()
    if not host or host in ("localhost", "127.0.0.1", DOMINIO_PLATAFORMA, "www." + DOMINIO_PLATAFORMA) \
            or host.endswith(".onrender.com") \
            or host == os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").lower():
        return None
    salvo = _DOMINIOS.get(host)
    if not salvo or time.time() - salvo[1] > 60:    # 60s: os outros workers também enxergam a troca
        if len(_DOMINIOS) > 500:
            _DOMINIOS.clear()
        try:
            ficha = Ficha.query.filter_by(dominio=host).first()
        except Exception:
            db.session.rollback()
            return None
        salvo = _DOMINIOS[host] = (ficha.slug if ficha else None, time.time())
    slug = salvo[0]
    if not slug:
        return None
    caminho = request.path
    if caminho == "/":
        g.dominio_proprio = True
        g.user = getattr(g, "user", None)
        return ficha_publica(slug)
    if caminho.startswith(("/f/", "/static/", "/logo", "/favicon")):
        return None
    return redirect("/")


@app.before_request
def carregar_usuario_e_csrf():
    g.user = None          # só contas APROVADAS entram na plataforma
    g.pendente = None      # conta Google que entrou, mas ainda espera aprovação
    uid = session.get("uid")
    if uid:
        u = db.session.get(Usuario, uid)
        if u is None or u.status == "bloqueado":
            session.pop("uid", None)
        elif u.aprovado:
            g.user = u
        else:
            g.pendente = u
    if request.method == "POST" and not request.path.startswith("/api/"):
        enviado = request.form.get("csrf_token", "")
        esperado = session.get("_csrf", "")
        if not enviado or not esperado or not secrets.compare_digest(enviado, esperado):
            abort(400)


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not g.user:
            if g.get("pendente"):
                return redirect(url_for("aguardando"))
            flash("Entre com a sua conta Google para continuar.", "error")
            return redirect(url_for("entrar", next=request.path))
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @wraps(f)
    @login_required
    def wrapper(*args, **kwargs):
        if not g.user.admin:
            abort(403)
        return f(*args, **kwargs)
    return wrapper


def ficha_do_usuario(fid):
    ficha = db.session.get(Ficha, fid)
    if not ficha:
        abort(404)
    return ficha


def slugify(texto):
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()[:40].strip("-")
    return t if len(t) >= 3 else (t + "-ficha").strip("-")


def gerar_slug(nome):
    base = slugify(nome)
    slug = base
    while Ficha.query.filter_by(slug=slug).first():
        slug = f"{base}-{secrets.token_hex(2)}"
    return slug


def parse_iso(valor):
    try:
        return datetime.strptime((valor or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def fmt_data(valor):
    d = parse_iso(valor)
    return d.strftime("%d/%m/%Y") if d else (valor or "")


def linhas(texto):
    """Quebra um texto em linhas limpas, sem hífen/bolinha no começo."""
    out = []
    for linha in (texto or "").splitlines():
        linha = re.sub(r"^\s*[-•*]\s*", "", linha).strip()
        if linha:
            out.append(linha)
    return out


def destaque(texto):
    """*palavra* vira <span class="hero-title-accent">palavra</span>."""
    seguro = str(escape(texto or ""))
    return Markup(re.sub(r"\*(.+?)\*", r'<span class="hero-title-accent">\1</span>', seguro))


def codigo_turma(turma):
    """'26/PEDI 006 - PEDICURE' → '26/PEDI 006' (só o código da turma)."""
    t = re.sub(r"\s+", " ", (turma or "").replace("\u00a0", " ")).strip(" -–—")
    t = re.split(r"\s+[-–—]\s*|\s*[-–—]\s+", t, maxsplit=1)[0]    # corta no "-" que separa código e curso
    return re.sub(r"\s+", " ", re.sub(r"[-–—]", " ", t)).strip()      # nenhum "-" na turma


def fmt_cpf(cpf):
    c = re.sub(r"\D", "", cpf or "")
    return f"{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}" if len(c) == 11 else (cpf or "")


def fmt_tel(tel):
    t = re.sub(r"\D", "", tel or "")
    if len(t) == 11:
        return f"({t[:2]}) {t[2:7]}-{t[7:]}"
    if len(t) == 10:
        return f"({t[:2]}) {t[2:6]}-{t[6:]}"
    return tel or ""


app.jinja_env.filters["destaque"] = destaque
app.jinja_env.filters["fmt_data"] = fmt_data
app.jinja_env.filters["fmt_cpf"] = fmt_cpf
app.jinja_env.filters["codigo_turma"] = lambda t: codigo_turma(t)
app.jinja_env.filters["fmt_tel"] = fmt_tel
app.jinja_env.filters["dt"] = lambda d: d.strftime("%d/%m/%Y %H:%M") if d else ""


# ── Paleta de cores ──────────────────────────────────────────────────────────
def _lum(r, g_, b):
    def canal(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * canal(r) + 0.7152 * canal(g_) + 0.0722 * canal(b)


def _contraste_com_branco(r, g_, b):
    return 1.05 / (_lum(r, g_, b) + 0.05)


def montar_paleta(cor):
    """Gera a paleta da ficha a partir de uma cor. Branco continua branco;
    só os tons da cor principal mudam. Cores muito claras são escurecidas
    para que títulos e botões continuem legíveis."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", cor or ""):
        cor = DEFAULT_COLOR
    r, g_, b = (int(cor[i:i + 2], 16) for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r / 255, g_ / 255, b / 255)
    ajustada = False
    while _contraste_com_branco(r, g_, b) < 4.0 and l > 0.05:
        l -= 0.02
        r, g_, b = (round(x * 255) for x in colorsys.hls_to_rgb(h, l, s))
        ajustada = True
    H, S, L = round(h * 360), round(s * 100), round(l * 100)
    sat_leve = round(min(10, S * 0.1))
    return {
        "hex": "#%02x%02x%02x" % (r, g_, b),
        "rgb": f"{r},{g_},{b}",
        "primary": f"{H} {S}% {L}%",
        "primary_light": f"{H} {round(S * 0.8)}% {min(L + 13, 70)}%",
        "hero_mid": f"{H} {round(S * 0.7)}% {min(L + 8, 70)}%",
        "accent": f"{H} {round(min(60, S * 0.6))}% 95%",
        "secondary": f"{H} {sat_leve}% 95%",
        "border": f"{H} {sat_leve}% 88%",
        "fg": "0 0% 100%",
        "ajustada": ajustada,
    }


# ── Turmas / opções ──────────────────────────────────────────────────────────
def nome_local_turma(t):
    nome = (t.get("local_nome") or "").strip()
    regiao = (t.get("local_regiao") or "").strip()
    base = f"{regiao} - {nome}" if regiao and nome else (nome or regiao)
    sala = (t.get("sala") or "").strip()
    if sala:
        base = f"{base} ({sala})"
    return base.upper()


def contar_inscritos(ficha):
    """Inscritos por turma para controlar as vagas. Conta pessoas únicas (CPF + curso),
    porque inscrições repetidas agora entram na aba INSCRIÇÕES."""
    def calcular():
        rows = (db.session.query(Inscricao.turma_uid, func.count(Inscricao.id))
                .filter(Inscricao.ficha_id == ficha.id, or_(Inscricao.unico.is_(True), Inscricao.unico.is_(None)))
                .group_by(Inscricao.turma_uid).all())
        return {uid: n for uid, n in rows}
    return em_cache(ficha.projeto_id, "vagas_ficha", ficha.id, calcular) if ficha.projeto_id else calcular()


def montar_opcoes(ficha, incluir_encerradas=False):
    contagem = contar_inscritos(ficha)
    hoje = datetime.now(TZ).date()
    opcoes = []
    for t in ficha.turmas:
        enc = parse_iso(t.get("encerramento"))
        encerrada = enc is not None and enc < hoje
        if encerrada and not incluir_encerradas:
            continue
        curso = (t.get("curso") or "").strip().upper()
        codigo = (t.get("codigo") or "").strip().upper()
        try:
            vagas = int(t.get("vagas") or 0)
        except ValueError:
            vagas = 0
        inscritos = contagem.get(t.get("uid"), 0)
        endereco = (t.get("endereco") or "").strip()
        if endereco and not endereco.startswith("📍"):
            endereco = "📍" + endereco
        opcoes.append({
            "id": t.get("uid"),
            "curso": curso,
            "local": nome_local_turma(t),
            "turma": f"{codigo} - {curso}" if codigo else curso,
            "codigo": codigo,
            "dias_aula": (t.get("dias") or "").strip(),
            "horario": (t.get("horario") or "").strip(),
            "data_inicio": fmt_data(t.get("inicio")),
            "encerramento": fmt_data(t.get("encerramento")),
            "endereco_curso": endereco,
            "vagas": vagas,
            "inscritos": inscritos,
            "restantes": max(vagas - inscritos, 0),
            "esgotada": vagas > 0 and inscritos >= vagas,
            "encerrada": encerrada,
        })
    return opcoes


def agrupar_por_curso(opcoes, escolhidos=None):
    grupos = OrderedDict()
    for op in opcoes:
        grupos.setdefault(op["curso"], []).append(op)
    return [{"curso": c, "emoji": emoji_do_curso(c, escolhidos), "turmas": ts} for c, ts in grupos.items()]


def opcao_por_id(ficha, opcao_id):
    for op in montar_opcoes(ficha):
        if op["id"] == str(opcao_id or ""):
            return op
    return None


def preencher_turma(form_data, op):
    for chave in ("curso", "local", "turma", "dias_aula", "horario",
                  "data_inicio", "encerramento", "endereco_curso"):
        form_data[chave] = op[chave]
    form_data["opcao_id"] = op["id"]


# ══════════════════════════════════════════════════════════════════════════════
# VALIDAÇÃO DA INSCRIÇÃO (mesmas regras do modelo original)
# ══════════════════════════════════════════════════════════════════════════════
def validar_nome(nome):
    if not nome or len(nome.strip()) < 5:
        return "Nome deve ter pelo menos 5 caracteres."
    partes = [p for p in nome.strip().split() if p]
    if len(partes) < 2:
        return "Informe nome e sobrenome."
    for p in partes:
        if not NAME_PATTERN.fullmatch(p):
            return "Nome contém caracteres inválidos."
    return None


def validar_cpf(cpf):
    nums = re.sub(r"\D", "", cpf or "")
    if len(nums) != 11 or len(set(nums)) == 1:
        return "CPF inválido."
    for i in range(2):
        total = sum(int(nums[j]) * (10 + i - j) for j in range(9 + i))
        esperado = (total * 10) % 11
        esperado = 0 if esperado >= 10 else esperado
        if esperado != int(nums[9 + i]):
            return "CPF inválido."
    return None


def validar_telefone(tel):
    nums = re.sub(r"\D", "", tel or "")
    if len(nums) < 10 or len(nums) > 11:
        return "Telefone inválido."
    if nums[:2] not in VALID_DDDS:
        return f"DDD {nums[:2]} inválido."
    return None


def validar_email(email, restrito):
    if restrito:
        if not ALLOWED_EMAIL_PATTERN.match(email or ""):
            return "Use um e-mail Gmail, Hotmail, Outlook ou Yahoo."
    elif not GENERIC_EMAIL_PATTERN.match(email or ""):
        return "E-mail inválido."
    return None


def validar_nascimento(nascimento, idade_minima):
    try:
        dn = datetime.strptime(nascimento or "", "%d/%m/%Y")
    except ValueError:
        return "Data de nascimento inválida. Use o formato dd/mm/aaaa."
    hoje = datetime.now(TZ)
    idade = hoje.year - dn.year - ((hoje.month, hoje.day) < (dn.month, dn.day))
    if idade < idade_minima or idade > 90:
        return f"Idade permitida: de {idade_minima} até 90 anos."
    return None


def validar_cep(cep):
    if not re.fullmatch(r"\d{5}-\d{3}", cep or ""):
        return "CEP inválido. Formato: 00000-000."
    return None


def validar_dados_pessoais(form, ficha):
    erros = []
    for e in (validar_nome(form.get("nome", "")),
              validar_cpf(form.get("cpf", "")),
              validar_telefone(form.get("telefone", "")),
              validar_nascimento(form.get("nascimento", ""), ficha.idade_minima or 0),
              validar_email(form.get("email", ""), ficha.restringir_email),
              validar_cep(form.get("cep", ""))):
        if e:
            erros.append(e)
    if not form.get("bairro", "").strip():
        erros.append("Informe seu bairro.")
    if form.get("genero", "") not in GENEROS:
        erros.append("Selecione o gênero.")
    return erros


# ══════════════════════════════════════════════════════════════════════════════
# EDITOR DE FICHAS (formulário de criação)
# ══════════════════════════════════════════════════════════════════════════════
def form_vazio():
    return {
        "nome_projeto": "", "titulo": "", "subtitulo": "",
        "beneficios": DEFAULTS["beneficios"],
        "destaque_titulo": DEFAULTS["destaque_titulo"],
        "destaque_texto": DEFAULTS["destaque_texto"],
        "proximos_passos": DEFAULTS["proximos_passos"], "projeto_id": "", "planilha": "", "aba_dashboard": "", "aba_leads": "",
        "cor_ficha": DEFAULT_COLOR, "idade_minima": "16", "slug": "",
        "restringir_email": False, "inscricoes_abertas": True,
        "locais": [{}], "turmas": [{}],
    }


MAX_PIXEL = 20000
RE_DOMINIO = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def normalizar_dominio(txt):
    """'https://Inscricoes.MeuSite.com.br/ficha' → 'inscricoes.meusite.com.br'"""
    d = (txt or "").strip().lower()
    d = re.sub(r"^[a-z]+://", "", d).split("/")[0].split("?")[0].split(":")[0].strip(".")
    return d


def hosts_da_plataforma():
    hosts = {"localhost", "127.0.0.1", DOMINIO_PLATAFORMA, "www." + DOMINIO_PLATAFORMA}
    for h in (request.host, os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")):
        if h:
            hosts.add(h.split(":")[0].lower())
    return hosts


def validar_dominio(dom, ficha):
    if not dom:
        return None
    if not RE_DOMINIO.match(dom):
        return "Domínio inválido. Exemplo: inscricoes.seusite.com.br"
    if dom in hosts_da_plataforma() or dom.endswith(".onrender.com"):
        return "Esse é o endereço da própria plataforma. Use um domínio seu."
    outra = Ficha.query.filter(Ficha.dominio == dom, Ficha.id != ficha.id).first()
    if outra:
        return f"Esse domínio já está na ficha “{outra.nome_projeto}”. Tire de lá primeiro."
    return None


def ficha_para_form(ficha):
    return {
        "nome_projeto": ficha.nome_projeto, "titulo": ficha.titulo,
        "subtitulo": ficha.subtitulo or "", "beneficios": ficha.beneficios or "",
        "destaque_titulo": ficha.destaque_titulo or "",
        "destaque_texto": ficha.destaque_texto or "",
        "proximos_passos": ficha.proximos_passos or "",
        "projeto_id": str(ficha.projeto_id or ""),
        "planilha": ficha.planilha_id or "",
        "aba_dashboard": ficha.gid_dashboard or "",
        "aba_leads": ficha.gid_leads or "",
        "cor_ficha": ficha.cor or DEFAULT_COLOR,
        "idade_minima": str(ficha.idade_minima if ficha.idade_minima is not None else 16),
        "slug": ficha.slug, "restringir_email": bool(ficha.restringir_email),
        "inscricoes_abertas": bool(ficha.inscricoes_abertas),
        "locais": ficha.locais or [{}], "turmas": ficha.turmas or [{}],
        "pixel_codigo": ficha.pixel_codigo or "",
        "pixel_meta_id": ficha.pixel_meta_id or "",
        "dominio": ficha.dominio or "",
        "emojis": ficha.emojis,
    }


def ler_formulario_editor(req):
    f = req.form
    fd = {k: f.get(k, "").strip() for k in (
        "nome_projeto", "titulo", "subtitulo", "beneficios", "destaque_titulo",
        "destaque_texto", "proximos_passos", "cor_ficha", "idade_minima", "planilha", "projeto_id",
        "aba_dashboard", "aba_leads")}
    # se a planilha ficou vazia mas um link de aba foi colado, pega o código dele
    if not fd["planilha"]:
        for campo in ("aba_leads", "aba_dashboard"):
            if "/spreadsheets/d/" in fd[campo]:
                fd["planilha"] = fd[campo]
                break
    fd["slug"] = f.get("slug", "").strip().lower()
    fd["restringir_email"] = bool(f.get("restringir_email"))
    fd["inscricoes_abertas"] = bool(f.get("inscricoes_abertas"))

    def lista(nome):
        return [v.strip() for v in f.getlist(nome)]

    nomes, regioes, enderecos = lista("local_nome[]"), lista("local_regiao[]"), lista("local_endereco[]")
    fd["locais"] = [
        {"nome": nomes[i],
         "regiao": regioes[i] if i < len(regioes) else "",
         "endereco": enderecos[i] if i < len(enderecos) else ""}
        for i in range(len(nomes))
    ]

    campos = ["uid", "curso", "codigo", "local_idx", "sala", "horario", "vagas",
              "dias", "inicio", "encerramento", "endereco"]
    colunas = {c: lista(f"turma_{c}[]") for c in campos}
    total = len(colunas["curso"])
    fd["turmas"] = [{c: (colunas[c][i] if i < len(colunas[c]) else "") for c in campos}
                    for i in range(total)]
    cursos_emoji, valores_emoji = lista("emoji_curso[]"), lista("emoji_valor[]")
    fd["emojis"] = {chave_curso(c): v[:16] for c, v in zip(cursos_emoji, valores_emoji) if c and v}
    return fd


def validar_editor(fd, ficha_atual=None):
    erros = {}
    for campo, msg in [("nome_projeto", "Informe o nome do projeto."),
                       ("titulo", "Informe o título."),
                       ("subtitulo", "Informe o subtítulo/slogan."),
                       ("beneficios", "Informe os benefícios.")]:
        if not fd.get(campo):
            erros[campo] = msg

    if not re.fullmatch(r"#[0-9a-fA-F]{6}", fd.get("cor_ficha", "")):
        erros["cor_ficha"] = "Escolha uma cor válida usando a paleta."

    if not (fd.get("projeto_id", "").isdigit() and db.session.get(Projeto, int(fd["projeto_id"]))):
        erros["projeto_id"] = "Escolha o projeto da ficha."
    if extrair_id_planilha(fd.get("planilha")) is None:
        erros["planilha"] = "Cole o link da planilha do Google (docs.google.com/spreadsheets/d/...) ou só o código dela."
    for campo, nome in (("aba_dashboard", "Dashboard"), ("aba_leads", "Lista de leads")):
        if extrair_gid(fd.get(campo)) is None:
            erros[campo] = f"Cole o link da aba {nome} (com #gid=...) ou só o número do gid."
        elif fd.get(campo) and not fd.get("planilha"):
            erros["planilha"] = "Informe o código ou link da planilha."

    try:
        idade = int(fd.get("idade_minima") or 0)
        if not 0 <= idade <= 90:
            raise ValueError
    except ValueError:
        erros["idade_minima"] = "Idade mínima deve ser um número entre 0 e 90."

    slug = fd.get("slug", "")
    if slug:
        if not SLUG_PATTERN.fullmatch(slug):
            erros["slug"] = "Use de 3 a 60 caracteres: letras minúsculas, números e hífen."
        else:
            existe = Ficha.query.filter_by(slug=slug).first()
            if existe and (not ficha_atual or existe.id != ficha_atual.id):
                erros["slug"] = "Esse link já está sendo usado por outra ficha."

    locais = fd.get("locais", [])
    if not locais:
        erros["locais"] = "Cadastre ao menos um local."
    for i, local in enumerate(locais):
        if not local.get("nome") or not local.get("endereco"):
            erros["locais"] = f"Preencha nome e endereço do Local {i + 1}."
            break

    turmas = fd.get("turmas", [])
    if not turmas:
        erros["turmas"] = "Adicione ao menos uma turma."
    for i, t in enumerate(turmas):
        n = i + 1
        faltando = [c for c in ("curso", "local_idx", "horario", "vagas", "dias",
                                "inicio", "encerramento") if not t.get(c)]
        if faltando:
            erros["turmas"] = f"Preencha todos os campos obrigatórios da Turma {n}."
            break
        try:
            idx = int(t["local_idx"])
            if not 0 <= idx < len(locais):
                raise ValueError
        except ValueError:
            erros["turmas"] = f"Escolha o local da Turma {n}."
            break
        try:
            if int(t["vagas"]) < 1:
                raise ValueError
        except ValueError:
            erros["turmas"] = f"Vagas da Turma {n} deve ser um número maior que zero."
            break
        ini, enc = parse_iso(t["inicio"]), parse_iso(t["encerramento"])
        if not ini or not enc:
            erros["turmas"] = f"Datas inválidas na Turma {n}."
            break
        if enc < ini:
            erros["turmas"] = f"O encerramento da Turma {n} é antes da data de início."
            break
    return erros


def ler_logo(arquivo):
    """Retorna (bytes, mime, nome) ou levanta ValueError com a mensagem."""
    if not arquivo or not arquivo.filename:
        return None
    ext = arquivo.filename.rsplit(".", 1)[-1].lower() if "." in arquivo.filename else ""
    if ext not in LOGO_TIPOS:
        raise ValueError("Formato de logo inválido. Use PNG, JPG, GIF, WebP ou SVG.")
    dados = arquivo.read()
    if not dados:
        return None
    if len(dados) > MAX_LOGO_MB * 1024 * 1024:
        raise ValueError(f"O logo deve ter no máximo {MAX_LOGO_MB}MB.")
    nome = re.sub(r"[^\w.\- ]", "", arquivo.filename)[:150] or f"logo.{ext}"
    return dados, LOGO_TIPOS[ext], nome


def aplicar_na_ficha(ficha, fd):
    ficha.nome_projeto = fd["nome_projeto"]
    ficha.titulo = fd["titulo"]
    ficha.subtitulo = fd["subtitulo"]
    ficha.beneficios = fd["beneficios"]
    ficha.destaque_titulo = fd["destaque_titulo"]
    ficha.destaque_texto = fd["destaque_texto"]
    ficha.proximos_passos = fd["proximos_passos"]
    ficha.projeto_id = int(fd["projeto_id"])
    ficha.planilha_id = extrair_id_planilha(fd.get("planilha")) or None
    ficha.gid_dashboard = (extrair_gid(fd.get("aba_dashboard")) or None) if ficha.planilha_id else None
    ficha.gid_leads = (extrair_gid(fd.get("aba_leads")) or None) if ficha.planilha_id else None
    ficha.cor = fd["cor_ficha"].lower()
    cursos_ficha = {chave_curso(t.get("curso")) for t in fd["turmas"]}
    ficha.emojis_json = json.dumps({k: v for k, v in (fd.get("emojis") or {}).items() if k in cursos_ficha},
                                   ensure_ascii=False) or None
    ficha.idade_minima = int(fd["idade_minima"] or 0)
    ficha.restringir_email = fd["restringir_email"]
    ficha.inscricoes_abertas = fd["inscricoes_abertas"]
    if fd.get("slug"):
        ficha.slug = fd["slug"]
    elif not ficha.slug:
        ficha.slug = gerar_slug(fd["nome_projeto"])

    locais = [{"nome": l["nome"], "regiao": l.get("regiao", ""), "endereco": l["endereco"]}
              for l in fd["locais"]]
    uids_existentes = {t.get("uid") for t in (ficha.turmas or [])}
    turmas = []
    for t in fd["turmas"]:
        local = locais[int(t["local_idx"])]
        uid = t.get("uid") if t.get("uid") in uids_existentes else uuid.uuid4().hex[:12]
        turmas.append({
            "uid": uid,
            "curso": t["curso"],
            "codigo": t.get("codigo", ""),
            "local_idx": int(t["local_idx"]),
            "local_nome": local["nome"],
            "local_regiao": local["regiao"],
            "sala": t.get("sala", ""),
            "horario": t["horario"],
            "vagas": int(t["vagas"]),
            "dias": t["dias"],
            "inicio": t["inicio"],
            "encerramento": t["encerramento"],
            "endereco": t.get("endereco") or local["endereco"],
        })
    ficha.locais = locais
    ficha.turmas = turmas


def avisar_planilha(ficha):
    """Desligado: não usamos mais Google Sheets."""
    return None


def render_editor(fd, ficha=None, erros=None, aviso_logo=False, externo=None):
    return render_template(
        "editor.html", fd=fd, ficha=ficha, erros=erros or {}, max_mb=MAX_LOGO_MB, externo=externo,
        base_template="base_externo.html" if externo else "base.html",
        aviso_logo=aviso_logo, email_servico=email_conta_servico(), emoji_auto=COURSE_EMOJIS,
        projetos=Projeto.query.order_by(Projeto.nome).all(),
        link_base=url_for("ficha_publica", slug="x", _external=True)[:-1],
    )


# ══════════════════════════════════════════════════════════════════════════════
# ROTAS — CONTA
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/")
def inicio():
    if g.user:
        return redirect(url_for("painel"))
    return render_template("landing.html")


@app.route("/cadastro", methods=["GET", "POST"])
def cadastro():
    if not LOGIN_SENHA_TESTE:
        return redirect(url_for("entrar"))
    if g.user:
        return redirect(url_for("painel"))
    dados, erro = {}, None
    if request.method == "POST":
        dados = {k: request.form.get(k, "").strip() for k in ("nome", "email")}
        senha = request.form.get("senha", "")
        dados["email"] = dados["email"].lower()
        if len(dados["nome"]) < 2:
            erro = "Informe seu nome."
        elif not GENERIC_EMAIL_PATTERN.match(dados["email"]):
            erro = "Informe um e-mail válido."
        elif len(senha) < 6:
            erro = "A senha precisa ter pelo menos 6 caracteres."
        elif senha != request.form.get("senha2", ""):
            erro = "As senhas não conferem."
        elif Usuario.query.filter_by(email=dados["email"]).first():
            erro = "Já existe uma conta com esse e-mail."
        else:
            u = Usuario(nome=dados["nome"], email=dados["email"], status="aprovado",
                        senha_hash=generate_password_hash(senha))
            db.session.add(u)
            db.session.commit()
            session.clear()
            session.permanent = True
            session["uid"] = u.id
            flash(f"Bem-vindo(a) à Fichly, {u.nome.split()[0]}! Crie sua primeira ficha.", "success")
            return redirect(url_for("painel"))
    return render_template("auth.html", modo="cadastro", dados=dados, erro=erro)


@app.route("/entrar/senha", methods=["GET", "POST"])
def entrar_senha():
    """Login antigo (e-mail e senha) — só nos testes automáticos locais."""
    if not LOGIN_SENHA_TESTE:
        return redirect(url_for("entrar"))
    if g.user:
        return redirect(url_for("painel"))
    dados, erro = {}, None
    if request.method == "POST":
        dados = {"email": request.form.get("email", "").strip().lower()}
        u = Usuario.query.filter_by(email=dados["email"]).first()
        if not u or not check_password_hash(u.senha_hash, request.form.get("senha", "")):
            erro = "E-mail ou senha incorretos."
        else:
            session.clear()
            session.permanent = True
            session["uid"] = u.id
            destino = request.args.get("next", "")
            if not destino.startswith("/") or destino.startswith("//"):
                destino = url_for("painel")
            return redirect(destino)
    return render_template("auth.html", modo="entrar", dados=dados, erro=erro)


# ══════════════════════════════════════════════════════════════════════════════
# LOGIN COM GOOGLE
# ══════════════════════════════════════════════════════════════════════════════
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"


def _google_trocar_codigo(codigo, redirect_uri):
    """Troca o código que o Google devolveu pelos dados da conta (e-mail, nome, foto)."""
    import urllib.request
    import urllib.parse as up
    corpo = up.urlencode({"code": codigo, "client_id": GOOGLE_CLIENT_ID, "client_secret": GOOGLE_CLIENT_SECRET,
                          "redirect_uri": redirect_uri, "grant_type": "authorization_code"}).encode()
    with urllib.request.urlopen(urllib.request.Request(GOOGLE_TOKEN, data=corpo), timeout=15) as r:
        token = json.loads(r.read().decode())
    req = urllib.request.Request(GOOGLE_USERINFO, headers={"Authorization": f"Bearer {token['access_token']}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


@app.route("/entrar")
def entrar():
    if g.user:
        return redirect(url_for("painel"))
    if g.get("pendente"):
        return redirect(url_for("aguardando"))
    destino = request.args.get("next", "")
    if destino.startswith("/") and not destino.startswith("//"):
        session["_destino"] = destino
    return render_template("entrar.html", google_ok=bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET),
                           login_teste=LOGIN_SENHA_TESTE)


@app.route("/entrar/google")
def entrar_google():
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        flash("O login com Google ainda não foi configurado no servidor.", "error")
        return redirect(url_for("entrar"))
    estado = secrets.token_urlsafe(24)
    session["_google_estado"] = estado
    params = {"client_id": GOOGLE_CLIENT_ID, "redirect_uri": url_for("google_retorno", _external=True),
              "response_type": "code", "scope": "openid email profile", "state": estado, "prompt": "select_account"}
    return redirect(GOOGLE_AUTH + "?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in params.items()))


@app.route("/entrar/google/retorno")
def google_retorno():
    estado = session.pop("_google_estado", None)
    if not estado or not secrets.compare_digest(estado, request.args.get("state", "")):
        flash("O login expirou. Tente entrar de novo.", "error")
        return redirect(url_for("entrar"))
    if request.args.get("error") or not request.args.get("code"):
        flash("Login com Google cancelado.", "error")
        return redirect(url_for("entrar"))
    try:
        info = _google_trocar_codigo(request.args["code"], url_for("google_retorno", _external=True))
    except Exception as exc:
        print(f"[Fichly] falha no login Google: {exc}", flush=True)
        flash("Não foi possível confirmar sua conta Google. Tente de novo.", "error")
        return redirect(url_for("entrar"))
    email = (info.get("email") or "").strip().lower()
    if not email or not info.get("email_verified"):
        flash("Sua conta Google precisa ter o e-mail verificado.", "error")
        return redirect(url_for("entrar"))
    u = Usuario.query.filter_by(google_sub=info.get("sub")).first() if info.get("sub") else None
    u = u or Usuario.query.filter_by(email=email).first()
    if not u:
        u = Usuario(nome=(info.get("name") or email.split("@")[0])[:120], email=email,
                    senha_hash=generate_password_hash(secrets.token_urlsafe(32)), status="pendente")
        db.session.add(u)
    if u.status == "bloqueado" and not u.admin:
        db.session.commit()
        flash("Esta conta não tem acesso à Fichly.", "error")
        return redirect(url_for("entrar"))
    u.google_sub = u.google_sub or info.get("sub")
    u.foto = (info.get("picture") or "")[:500] or u.foto
    if info.get("name"):
        u.nome = info["name"][:120]
    if u.admin and u.status != "aprovado":
        u.status, u.aprovado_em = "aprovado", agora()
    if not u.status:
        u.status = "pendente"      # contas antigas (e-mail e senha) também passam pela aprovação
    u.ultimo_acesso = agora()
    db.session.commit()
    destino = session.pop("_destino", None)
    session.clear()
    session.permanent = True
    session["uid"] = u.id
    if not u.aprovado:
        return redirect(url_for("aguardando"))
    flash(f"Olá, {u.nome.split()[0]}!", "success")
    return redirect(destino or url_for("painel"))


@app.route("/aguardando")
def aguardando():
    if g.user:
        return redirect(url_for("painel"))
    if not g.get("pendente"):
        return redirect(url_for("entrar"))
    return render_template("aguardando.html", u=g.pendente, email_admin=EMAIL_ADMIN)


# ── Usuários (só a conta principal) ──────────────────────────────────────────
@app.route("/usuarios", methods=["GET", "POST"])
@admin_required
def usuarios():
    if request.method == "POST":
        u = db.session.get(Usuario, request.form.get("uid", type=int) or 0)
        acao = request.form.get("acao")
        if not u or u.admin:
            flash("Essa conta não pode ser alterada.", "error")
        elif acao == "aprovar":
            u.status, u.aprovado_em = "aprovado", agora()
            flash(f"{u.nome} agora tem acesso à Fichly.", "success")
        elif acao == "bloquear":
            u.status = "bloqueado"
            flash(f"Acesso de {u.nome} bloqueado.", "success")
        elif acao == "recusar":
            u.status = "bloqueado"
            flash(f"Pedido de {u.nome} recusado.", "success")
        db.session.commit()
        return redirect(url_for("usuarios"))
    todos = Usuario.query.order_by(Usuario.criado_em.desc()).all()
    grupos = {"pendente": [], "aprovado": [], "bloqueado": []}
    for u in todos:
        grupos["aprovado" if u.aprovado else (u.status if u.status in grupos else "pendente")].append(u)
    return render_template("usuarios.html", grupos=grupos)


@app.context_processor
def contas_pendentes():
    if g.get("user") is not None and g.user.admin:
        try:
            n = Usuario.query.filter(or_(Usuario.status.is_(None), Usuario.status == "pendente"),
                                     Usuario.email != EMAIL_ADMIN).count()
        except Exception:
            n = 0
        return {"contas_pendentes": n}
    return {"contas_pendentes": 0}


@app.route("/sair", methods=["POST"])
def sair():
    session.clear()
    return redirect(url_for("inicio"))


# ══════════════════════════════════════════════════════════════════════════════
# ROTAS — PAINEL
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/painel")
@login_required
def painel():
    """Depois do login: escolher qual projeto acessar."""
    projetos = Projeto.query.order_by(Projeto.nome).all()
    n_fichas = dict(db.session.query(Ficha.projeto_id, func.count(Ficha.id))
                    .filter(or_(Ficha.status_aprovacao.is_(None), Ficha.status_aprovacao != "pendente"))
                    .group_by(Ficha.projeto_id).all())
    n_pend = dict(db.session.query(Ficha.projeto_id, func.count(Ficha.id))
                  .filter(Ficha.status_aprovacao == "pendente").group_by(Ficha.projeto_id).all())
    n_leads = dict(db.session.query(Inscricao.projeto_id, func.count(Inscricao.id))
                   .filter(Inscricao.projeto_id.isnot(None)).group_by(Inscricao.projeto_id).all())
    sem_projeto = Ficha.query.filter(Ficha.projeto_id.is_(None)).order_by(Ficha.nome_projeto).all()
    return render_template("projetos.html", projetos=projetos, n_fichas=n_fichas,
                           n_leads=n_leads, n_pend=n_pend, sem_projeto=sem_projeto)


@app.route("/projetos/novo", methods=["POST"])
@login_required
def novo_projeto():
    nome = re.sub(r"\s+", " ", request.form.get("nome", "")).strip().upper()[:80]
    if len(nome) < 2:
        flash("Digite o nome do projeto.", "error")
    elif Projeto.query.filter(func.upper(Projeto.nome) == nome).first():
        flash(f"O projeto {nome} já existe.", "error")
    else:
        pr = Projeto(nome=nome, criado_por=g.user.nome)
        db.session.add(pr)
        db.session.commit()
        flash(f"Projeto {nome} adicionado.", "success")
        return redirect(url_for("projeto_home", pid=pr.id))
    return redirect(url_for("painel"))


# ── Escala: "primeira inscrição" (CPF + curso) e cache curto ─────────────────
def recalcular_projeto(pid):
    """Grava em cada lead o projeto e se ele é a 1ª inscrição do CPF + curso.
    Só escreve nas linhas que precisam mudar (rápido quando já está quase tudo certo)."""
    with db.engine.begin() as conn:
        if db.engine.dialect.name == "postgresql":
            conn.execute(text("SET LOCAL work_mem = '64MB'"))
        conn.execute(text("UPDATE inscricoes SET projeto_id = :p WHERE ficha_id IN "
                          "(SELECT id FROM fichas WHERE projeto_id = :p) AND (projeto_id IS NULL OR projeto_id <> :p)"),
                     {"p": pid})
        # chave das FILTRADAS: CPF + curso + turma (turma diferente = outra linha)
        # 1) marcada como 1ª mas existe inscrição anterior do mesmo CPF + curso + turma → não é a 1ª
        conn.execute(text("UPDATE inscricoes SET unico = FALSE WHERE projeto_id = :p AND unico = TRUE AND EXISTS ("
                          "SELECT 1 FROM inscricoes o WHERE o.projeto_id = :p AND o.cpf = inscricoes.cpf "
                          "AND o.curso = inscricoes.curso AND COALESCE(o.turma, '') = COALESCE(inscricoes.turma, '') "
                          "AND o.id < inscricoes.id)"), {"p": pid})
        # 2) grupos sem nenhuma 1ª marcada → marca a mais antiga
        conn.execute(text("UPDATE inscricoes SET unico = TRUE WHERE id IN ("
                          "SELECT MIN(id) FROM inscricoes WHERE projeto_id = :p GROUP BY cpf, curso, COALESCE(turma, '') "
                          "HAVING SUM(CASE WHEN unico = TRUE THEN 1 ELSE 0 END) = 0)"), {"p": pid})
        # 3) o que sobrou sem marca não é a 1ª
        conn.execute(text("UPDATE inscricoes SET unico = FALSE WHERE projeto_id = :p AND unico IS NULL"), {"p": pid})
    invalidar_cache(pid)


# ── Tudo que chega nas INSCRIÇÕES fica em MAIÚSCULAS (evita repetida só por letra maiúscula/minúscula)
CAMPOS_MAIUSCULOS = ("nome", "genero", "bairro", "local", "curso", "turma", "dias_aula", "horario",
                     "endereco_curso", "como_conheceu", "endereco_aluno")


def maiusculo(v):
    if v is None:
        return None
    return re.sub(r"\s+", " ", str(v)).strip().upper()


@event.listens_for(Inscricao, "before_insert")
@event.listens_for(Inscricao, "before_update")
def _inscricao_maiusculas(_mapper, _conn, insc):
    for campo in CAMPOS_MAIUSCULOS:
        v = getattr(insc, campo)
        if v is not None and v != maiusculo(v):
            setattr(insc, campo, maiusculo(v))
    if insc.email:
        insc.email = insc.email.strip().lower()


def migrar_maiusculas():
    """Uma vez só: passa os leads antigos para maiúsculas e refaz as FILTRADAS (CPF + curso + turma)."""
    try:
        with db.engine.begin() as conn:
            conn.execute(text("CREATE TABLE IF NOT EXISTS fichly_migracoes (nome VARCHAR(60) PRIMARY KEY)"))
            if db.engine.dialect.name == "postgresql":
                feito = conn.execute(text("INSERT INTO fichly_migracoes (nome) VALUES ('maiusculas_turma_v1') "
                                          "ON CONFLICT DO NOTHING RETURNING nome")).first()
            else:
                feito = conn.execute(text("INSERT OR IGNORE INTO fichly_migracoes (nome) VALUES ('maiusculas_turma_v1')")).rowcount
        if not feito:
            return
        print("[Fichly] passando leads antigos para MAIÚSCULAS e refazendo as Filtradas…", flush=True)
        with db.engine.begin() as conn:
            if db.engine.dialect.name == "postgresql":
                conn.execute(text("SET LOCAL work_mem = '64MB'"))
            sets = ", ".join(f"{c} = UPPER({c})" for c in CAMPOS_MAIUSCULOS) + ", email = LOWER(email)"
            onde = " OR ".join(f"{c} <> UPPER({c})" for c in CAMPOS_MAIUSCULOS) + " OR email <> LOWER(email)"
            conn.execute(text(f"UPDATE inscricoes SET {sets} WHERE {onde}"))
        for (pid,) in db.session.query(Projeto.id).all():
            recalcular_projeto(pid)
        db.session.remove()
        print("[Fichly] maiúsculas e Filtradas prontas.", flush=True)
    except Exception as exc:
        db.session.remove()
        print(f"[Fichly] AVISO: migração de maiúsculas: {exc}", flush=True)


EXECUTOR_RECALCULO = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recalculo")
_RECALCULANDO = set()


def agendar_recalculo(pid):
    """Recalcula em segundo plano (para volumes grandes não travarem a página)."""
    if not pid or pid in _RECALCULANDO:
        return
    _RECALCULANDO.add(pid)

    def tarefa():
        try:
            with app.app_context():
                recalcular_projeto(pid)
        except Exception as exc:  # pragma: no cover
            print(f"[Fichly] recálculo do projeto {pid} falhou: {exc}", flush=True)
        finally:
            _RECALCULANDO.discard(pid)
    EXECUTOR_RECALCULO.submit(tarefa)


def recalcular_grupo(pid, cpf, curso):
    """Recalcula a 1ª inscrição de um CPF + curso, separando por TURMA
    (depois de inscrever, editar CPF/curso/turma ou excluir). Mesmo CPF + curso em turma diferente = outra linha."""
    if not pid or not cpf or curso is None:
        return
    curso = maiusculo(curso)
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE inscricoes SET unico = (id = (SELECT MIN(o.id) FROM inscricoes o "
                          "WHERE o.projeto_id = :p AND o.cpf = :c AND o.curso = :cu "
                          "AND COALESCE(o.turma, '') = COALESCE(inscricoes.turma, ''))) "
                          "WHERE projeto_id = :p AND cpf = :c AND curso = :cu"),
                     {"p": pid, "c": cpf, "cu": curso})
    invalidar_cache(pid)


def garantir_unicos(pr):
    """Se o projeto tem leads sem a marca (ex.: logo após atualizar a Fichly), calcula.
    Poucos: calcula na hora. Muitos: em segundo plano (a página abre normalmente)."""
    ids = db.session.query(Ficha.id).filter(Ficha.projeto_id == pr.id)
    pendentes = (db.session.query(Inscricao.id)
                 .filter(Inscricao.ficha_id.in_(ids), or_(Inscricao.unico.is_(None), Inscricao.projeto_id.is_(None)))
                 .limit(5001).count())
    if not pendentes:   # leads que chegaram pelo endpoint (sem ficha)
        pendentes = (db.session.query(Inscricao.id)
                     .filter(Inscricao.projeto_id == pr.id, Inscricao.unico.is_(None)).limit(5001).count())
    if not pendentes:
        return
    db.session.commit()
    if pendentes <= 5000:
        recalcular_projeto(pr.id)
    else:
        agendar_recalculo(pr.id)


_CACHE, _VERSAO_CACHE = {}, {}
CACHE_SEGUNDOS = 45


def invalidar_cache(pid):
    _VERSAO_CACHE[pid] = _VERSAO_CACHE.get(pid, 0) + 1


def em_cache(pid, nome, chave, fn, segundos=None, fixo=False):
    """Guarda por até 45 s resultados pesados (dashboard, contagens). Qualquer alteração
    no projeto invalida na hora neste servidor."""
    k = (pid, "fixo" if fixo else _VERSAO_CACHE.get(pid, 0), nome, chave)
    agora_ = datetime.now().timestamp()
    item = _CACHE.get(k)
    if item and item[0] > agora_:
        return item[1]
    valor = fn()
    if len(_CACHE) > 400:
        for kk in [kk for kk, (exp, _v) in _CACHE.items() if exp <= agora_] or list(_CACHE)[:200]:
            _CACHE.pop(kk, None)
    _CACHE[k] = (agora_ + (segundos or CACHE_SEGUNDOS), valor)
    return valor


def fichas_aprovadas(pr):
    return pr.fichas.filter(or_(Ficha.status_aprovacao.is_(None), Ficha.status_aprovacao != "pendente"))


def projeto_ou_404(pid):
    pr = db.session.get(Projeto, pid)
    if not pr:
        abort(404)
    return pr


@app.route("/p/<int:pid>")
@login_required
def projeto_home(pid):
    pr = projeto_ou_404(pid)
    fichas = fichas_aprovadas(pr).order_by(Ficha.atualizado_em.desc()).all()
    pendentes = pr.fichas.filter(Ficha.status_aprovacao == "pendente").order_by(Ficha.criado_em.desc()).all()
    contagens = dict(db.session.query(Inscricao.ficha_id, func.count(Inscricao.id))
                     .filter(Inscricao.ficha_id.in_([f.id for f in fichas] or [0]))
                     .group_by(Inscricao.ficha_id).all())
    link_solic = (url_for("solicitar_ficha", token=pr.token_solicitacao, _external=True)
                  if pr.token_solicitacao else None)
    return render_template("projeto.html", pr=pr, fichas=fichas, contagens=contagens,
                           pendentes=pendentes, link_solic=link_solic,
                           total_leads=sum(contagens.values()), paleta=montar_paleta)


# ── Link de solicitação de ficha (pessoa de fora preenche, equipe aprova) ─────
@app.route("/p/<int:pid>/solicitacao/link", methods=["POST"])
@login_required
def gerar_link_solicitacao(pid):
    pr = projeto_ou_404(pid)
    if request.form.get("acao") == "desativar":
        pr.token_solicitacao = None
        flash("Link de solicitação desativado. Quem tiver o link antigo não consegue mais enviar.", "success")
    else:
        pr.token_solicitacao = secrets.token_urlsafe(16)
        pr.token_criado_por = g.user.id
        flash("Novo link de solicitação gerado. O link anterior (se havia) parou de funcionar.", "success")
    db.session.commit()
    return redirect(url_for("projeto_home", pid=pid))


def projeto_por_token(token):
    pr = Projeto.query.filter_by(token_solicitacao=token).first() if token else None
    if not pr:
        abort(404)
    return pr


@app.route("/s/<token>", methods=["GET", "POST"])
def solicitar_ficha(token):
    """Formulário de criação de ficha para quem NÃO tem login. Vira uma ficha pendente."""
    pr = projeto_por_token(token)
    if request.method == "GET":
        fd = form_vazio()
        fd["projeto_id"] = str(pr.id)
        return render_editor(fd, externo=pr)
    fd = ler_formulario_editor(request)
    fd["projeto_id"] = str(pr.id)
    fd["slug"] = ""
    fd["planilha"] = fd["aba_dashboard"] = fd["aba_leads"] = ""
    fd["inscricoes_abertas"] = True
    fd["solicitante_nome"] = request.form.get("solicitante_nome", "").strip()[:120]
    fd["solicitante_contato"] = request.form.get("solicitante_contato", "").strip()[:160]
    erros = validar_editor(fd)
    if len(fd["solicitante_nome"]) < 3:
        erros["solicitante_nome"] = "Informe seu nome."
    if len(fd["solicitante_contato"]) < 8:
        erros["solicitante_contato"] = "Informe seu WhatsApp ou e-mail."
    try:
        logo1 = ler_logo(request.files.get("logo1_file"))
        logo2 = ler_logo(request.files.get("logo2_file"))
    except ValueError as exc:
        erros["logo"] = str(exc)
        logo1 = logo2 = None
    if erros:
        enviou_logo = any(request.files.get(k) and request.files[k].filename
                          for k in ("logo1_file", "logo2_file"))
        return render_editor(fd, erros=erros, aviso_logo=enviou_logo, externo=pr)
    dono = db.session.get(Usuario, pr.token_criado_por or 0) or Usuario.query.order_by(Usuario.id).first()
    ficha = Ficha(usuario_id=dono.id, status_aprovacao="pendente",
                  solicitante_nome=fd["solicitante_nome"], solicitante_contato=fd["solicitante_contato"])
    aplicar_na_ficha(ficha, fd)
    if logo1:
        ficha.logo1, ficha.logo1_mime, ficha.logo1_nome = logo1
    if logo2:
        ficha.logo2, ficha.logo2_mime, ficha.logo2_nome = logo2
    db.session.add(ficha)
    db.session.commit()
    return render_template("solicitacao_enviada.html", pr=pr, ficha=ficha)


@app.route("/painel/fichas/<int:fid>/aprovar", methods=["POST"])
@login_required
def aprovar_ficha(fid):
    ficha = ficha_do_usuario(fid)
    ficha.status_aprovacao = "aprovada"
    ficha.atualizado_em = agora()
    db.session.commit()
    flash("✅ Ficha APROVADA e publicada. O link já está funcionando.", "success")
    avisar_planilha(ficha)
    return redirect(url_for("detalhe_ficha", fid=fid))


@app.route("/painel/nova", methods=["GET", "POST"])
@login_required
def nova_ficha():
    if request.method == "GET":
        fd = form_vazio()
        fd["projeto_id"] = request.args.get("projeto", "")
        return render_editor(fd)
    fd = ler_formulario_editor(request)
    erros = validar_editor(fd)
    try:
        logo1 = ler_logo(request.files.get("logo1_file"))
        logo2 = ler_logo(request.files.get("logo2_file"))
    except ValueError as exc:
        erros["logo"] = str(exc)
        logo1 = logo2 = None
    if erros:
        enviou_logo = any(request.files.get(k) and request.files[k].filename
                          for k in ("logo1_file", "logo2_file"))
        return render_editor(fd, erros=erros, aviso_logo=enviou_logo)

    ficha = Ficha(usuario_id=g.user.id)
    aplicar_na_ficha(ficha, fd)
    if logo1:
        ficha.logo1, ficha.logo1_mime, ficha.logo1_nome = logo1
    if logo2:
        ficha.logo2, ficha.logo2_mime, ficha.logo2_nome = logo2
    db.session.add(ficha)
    db.session.commit()
    flash("Ficha criada! Confira abaixo como ela ficou e compartilhe o link.", "success")
    avisar_planilha(ficha)
    return redirect(url_for("detalhe_ficha", fid=ficha.id))


@app.route("/painel/fichas/<int:fid>/editar", methods=["GET", "POST"])
@login_required
def editar_ficha(fid):
    ficha = ficha_do_usuario(fid)
    projeto_antes = ficha.projeto_id
    if request.method == "GET":
        return render_editor(ficha_para_form(ficha), ficha=ficha)
    fd = ler_formulario_editor(request)
    fd["pixel_codigo"] = request.form.get("pixel_codigo", "").strip()
    fd["pixel_meta_id"] = re.sub(r"[\s.\-]", "", request.form.get("pixel_meta_id", ""))
    if not fd["pixel_meta_id"] and re.fullmatch(r"\d{10,20}", re.sub(r"\s", "", fd["pixel_codigo"])):
        fd["pixel_meta_id"], fd["pixel_codigo"] = re.sub(r"\s", "", fd["pixel_codigo"]), ""   # colou só o número no campo de código
    fd["dominio"] = normalizar_dominio(request.form.get("dominio", ""))
    erros = validar_editor(fd, ficha_atual=ficha)
    erro_dom = validar_dominio(fd["dominio"], ficha)
    if erro_dom:
        erros["dominio"] = erro_dom
    if fd["pixel_meta_id"] and not re.fullmatch(r"\d{10,20}", fd["pixel_meta_id"]):
        erros["pixel_meta_id"] = "O ID do Pixel da Meta tem só números (ex.: 1099861115952830)."
    if len(fd["pixel_codigo"]) > MAX_PIXEL:
        erros["pixel_codigo"] = f"Código muito grande (máximo {MAX_PIXEL // 1000} mil caracteres)."
    try:
        logo1 = ler_logo(request.files.get("logo1_file"))
        logo2 = ler_logo(request.files.get("logo2_file"))
    except ValueError as exc:
        erros["logo"] = str(exc)
        logo1 = logo2 = None
    if erros:
        enviou_logo = any(request.files.get(k) and request.files[k].filename
                          for k in ("logo1_file", "logo2_file"))
        return render_editor(fd, ficha=ficha, erros=erros, aviso_logo=enviou_logo)

    aplicar_na_ficha(ficha, fd)
    ficha.pixel_codigo = fd["pixel_codigo"] or None
    ficha.pixel_meta_id = fd["pixel_meta_id"] or None
    ficha.dominio = fd["dominio"] or None
    _DOMINIOS.clear()
    for n, novo in ((1, logo1), (2, logo2)):
        if novo:
            setattr(ficha, f"logo{n}", novo[0])
            setattr(ficha, f"logo{n}_mime", novo[1])
            setattr(ficha, f"logo{n}_nome", novo[2])
        elif request.form.get(f"remover_logo{n}"):
            setattr(ficha, f"logo{n}", None)
            setattr(ficha, f"logo{n}_mime", None)
            setattr(ficha, f"logo{n}_nome", None)
    ficha.atualizado_em = agora()
    db.session.commit()
    if ficha.projeto_id != projeto_antes:
        Inscricao.query.filter(Inscricao.ficha_id == ficha.id).update(
            {"projeto_id": ficha.projeto_id, "unico": None}, synchronize_session=False)
        db.session.commit()
        for pid_ in (projeto_antes, ficha.projeto_id):
            if pid_:
                agendar_recalculo(pid_)
    invalidar_cache(ficha.projeto_id)
    flash("Alterações salvas. A ficha pública já está atualizada.", "success")
    avisar_planilha(ficha)
    return redirect(url_for("detalhe_ficha", fid=ficha.id))


@app.route("/painel/fichas/<int:fid>")
@login_required
def detalhe_ficha(fid):
    ficha = ficha_do_usuario(fid)
    pendentes = 0
    if ficha.planilha_id:
        pendentes = ficha.inscricoes.filter(
            or_(Inscricao.planilha_status.is_(None), Inscricao.planilha_status == "erro")).count()
    opcoes = montar_opcoes(ficha, incluir_encerradas=True)
    total = ficha.inscricoes.count()
    return render_template("detalhe.html", ficha=ficha, opcoes=opcoes, total=total,
                           pal=montar_paleta(ficha.cor), pendentes=pendentes,
                           mensagem=mensagem_pronta(ficha),
                           qr_publico=url_for("qrcode_publico", slug=ficha.slug, _external=True),
                           tem_link_publico=bool(link_publico(ficha.projeto)),
                           email_servico=email_conta_servico(),
                           link=link_ficha(ficha), link_padrao=url_for("ficha_publica", slug=ficha.slug, _external=True))


@app.route("/painel/fichas/<int:fid>/status", methods=["POST"])
@login_required
def alternar_status(fid):
    ficha = ficha_do_usuario(fid)
    ficha.inscricoes_abertas = not ficha.inscricoes_abertas
    db.session.commit()
    flash("Inscrições abertas." if ficha.inscricoes_abertas else "Inscrições encerradas.", "success")
    return redirect(request.form.get("voltar_para") or url_for("detalhe_ficha", fid=fid))


def link_publico(pr):
    """O link "qualquer pessoa com o link pode ver" do projeto (ou None se desativado)."""
    if not pr:
        return None
    return pr.compartilhamentos.filter_by(publico=True, ativo=True).first()


def links_publicos_ficha(ficha):
    """Links da plataforma (sem login, só visualização) do Dashboard e da Lista de leads do PROJETO inteiro
    (todas as fichas do projeto, não só esta)."""
    c = link_publico(ficha.projeto)
    if not c:
        return None, None
    return (url_for("leads_compartilhado", token=c.token, aba="dashboard", _external=True),
            url_for("leads_compartilhado", token=c.token, aba="filtradas", _external=True))


def link_ficha(ficha):
    """Endereço público da ficha: o domínio próprio (se tiver) ou o link padrão da plataforma."""
    if ficha.dominio:
        return f"https://{ficha.dominio}/"
    return url_for("ficha_publica", slug=ficha.slug, _external=True)


def mensagem_pronta(ficha):
    link = link_ficha(ficha)
    partes = [f"Segue o link da ficha ( {ficha.nome_projeto.upper()} ):", "", f"FICHA: {link}"]
    dash, lista = links_publicos_ficha(ficha)
    if dash:
        partes += ["", "📊 Dashboard:", "", dash, "", "📋 Lista de leads:", "", lista]
    return "\n".join(partes)


@app.route("/p/<int:pid>/link-publico", methods=["POST"])
@login_required
def alternar_link_publico(pid):
    pr = projeto_ou_404(pid)
    c = pr.compartilhamentos.filter_by(publico=True).first()
    if request.form.get("acao") == "desativar":
        if c:
            c.ativo = False
        flash("Link público desativado. Quem tinha o link não consegue mais ver.", "success")
    else:
        if not c:
            c = Compartilhamento(projeto_id=pr.id, token=secrets.token_urlsafe(18), publico=True,
                                 nome="Qualquer pessoa com o link", permissao="ver", criado_por=g.user.nome)
            db.session.add(c)
        c.ativo, c.permissao = True, "ver"
        flash("Pronto: qualquer pessoa com o link pode ver o Controle de leads (sem editar).", "success")
    db.session.commit()
    destino = request.form.get("voltar", "")
    return redirect(destino if destino.startswith("/") and not destino.startswith("//")
                    else url_for("controle_leads", pid=pid))


@app.route("/painel/fichas/<int:fid>/planilha/reenviar", methods=["POST"])
@login_required
def reenviar_planilha(fid):
    ficha = ficha_do_usuario(fid)
    if not ficha.planilha_id:
        flash("Essa ficha não tem planilha configurada.", "error")
        return redirect(url_for("detalhe_ficha", fid=fid))
    problema = testar_planilha(ficha.planilha_id, ficha.gid_leads)
    if problema:
        flash(f"Não foi possível enviar: {problema}.", "error")
        return redirect(url_for("detalhe_ficha", fid=fid))
    ids = [i.id for i in ficha.inscricoes.filter(
        or_(Inscricao.planilha_status.is_(None), Inscricao.planilha_status == "erro"))
        .order_by(Inscricao.criado_em).all()]
    for iid in ids:
        Inscricao.query.filter_by(id=iid).update({"planilha_status": None})
    db.session.commit()
    EXECUTOR_PLANILHA.submit(_reenviar_em_ordem, ids)
    flash(f"Enviando {len(ids)} inscrição(ões) para a planilha. Atualize a página em alguns segundos.", "success")
    return redirect(url_for("detalhe_ficha", fid=fid))


def _reenviar_em_ordem(ids):
    for iid in ids:
        _enviar_inscricao_planilha(iid)


@app.route("/painel/fichas/<int:fid>/duplicar", methods=["POST"])
@login_required
def duplicar_ficha(fid):
    orig = ficha_do_usuario(fid)
    nova = Ficha(usuario_id=g.user.id)
    for col in ("nome_projeto", "titulo", "subtitulo", "beneficios", "destaque_titulo",
                "destaque_texto", "proximos_passos", "cor", "idade_minima",
                "restringir_email", "projeto_id", "planilha_id", "gid_dashboard", "gid_leads", "locais_json", "logo1", "logo1_mime", "logo1_nome",
                "logo2", "logo2_mime", "logo2_nome"):
        setattr(nova, col, getattr(orig, col))
    nova.nome_projeto = (orig.nome_projeto + " (cópia)")[:120]
    nova.slug = gerar_slug(orig.nome_projeto)
    nova.inscricoes_abertas = False
    turmas = orig.turmas
    for t in turmas:
        t["uid"] = uuid.uuid4().hex[:12]
    nova.turmas = turmas
    db.session.add(nova)
    db.session.commit()
    flash("Ficha duplicada (com inscrições fechadas). Ajuste o que precisar e abra as inscrições.", "success")
    return redirect(url_for("editar_ficha", fid=nova.id))


@app.route("/painel/fichas/<int:fid>/excluir", methods=["POST"])
@login_required
def excluir_ficha(fid):
    ficha = ficha_do_usuario(fid)
    nome = ficha.nome_projeto
    pid = ficha.projeto_id
    Inscricao.query.filter(Inscricao.ficha_id == ficha.id).delete(synchronize_session=False)
    db.session.delete(ficha)
    db.session.commit()
    if pid:
        agendar_recalculo(pid)
    flash(f"Ficha “{nome}” excluída.", "success")
    return redirect(url_for("projeto_home", pid=pid) if pid else url_for("painel"))


@app.route("/painel/fichas/<int:fid>/qrcode.png")
@login_required
def qrcode_png(fid):
    return _resposta_qrcode(ficha_do_usuario(fid))


def _resposta_qrcode(ficha):
    import qrcode
    from qrcode.image.pure import PyPNGImage
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=3)
    qr.add_data(link_ficha(ficha))
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(image_factory=PyPNGImage).save(buf)
    resp = Response(buf.getvalue(), mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=600"
    if request.args.get("baixar"):
        resp.headers["Content-Disposition"] = f'attachment; filename="qrcode-{ficha.slug}.png"'
    return resp


@app.route("/f/<slug>/qrcode.png")
def qrcode_publico(slug):
    """QR Code público da ficha (é só o link dela). Usado na mensagem copiada,
    para a imagem aparecer quando colada em e-mail, Google Docs, Word etc."""
    ficha = Ficha.query.filter_by(slug=slug).first_or_404()
    if ficha.pendente:
        abort(404)
    return _resposta_qrcode(ficha)


def _filtrar_inscricoes(ficha):
    q = ficha.inscricoes
    turma = request.args.get("turma", "").strip()
    busca = request.args.get("q", "").strip()
    if turma:
        q = q.filter(Inscricao.turma_uid == turma)
    if busca:
        digitos = re.sub(r"\D", "", busca)
        condicoes = [Inscricao.nome.ilike(f"%{busca}%"), Inscricao.protocolo.ilike(f"%{busca}%")]
        if digitos:
            condicoes += [Inscricao.cpf.like(f"%{digitos}%"), Inscricao.telefone.like(f"%{digitos}%")]
        q = q.filter(or_(*condicoes))
    return q.order_by(Inscricao.criado_em.desc()), turma, busca


@app.route("/painel/fichas/<int:fid>/inscritos")
@login_required
def inscritos(fid):
    ficha = ficha_do_usuario(fid)
    q, turma, busca = _filtrar_inscricoes(ficha)
    return render_template("inscritos.html", ficha=ficha, inscricoes=q.limit(300).all(),
                           opcoes=montar_opcoes(ficha, incluir_encerradas=True),
                           turma_sel=turma, busca=busca, total=ficha.inscricoes.count())


@app.route("/painel/fichas/<int:fid>/inscritos.csv")
@login_required
def exportar_csv(fid):
    ficha = ficha_do_usuario(fid)
    q, _, _ = _filtrar_inscricoes(ficha)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Data", "Protocolo", "Nome", "Gênero", "CPF", "Nascimento", "Whatsapp",
                "Email", "CEP", "Bairro", "Local do Curso", "Curso", "Turma", "Dias de Aula",
                "Horário", "Data de Início", "Encerramento", "Endereço do Curso", "Como Conheceu"])
    for i in q.yield_per(1000):
        w.writerow([i.criado_em.strftime("%d/%m/%Y %H:%M:%S") if i.criado_em else "",
                    i.protocolo, i.nome, i.genero, i.cpf, i.nascimento, i.telefone, i.email,
                    i.cep, i.bairro, i.local, i.curso, i.turma, i.dias_aula, i.horario,
                    i.data_inicio, i.encerramento, i.endereco_curso, i.como_conheceu])
    nome = f"inscritos-{ficha.slug}-{datetime.now(TZ):%Y%m%d}.csv"
    return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.route("/painel/fichas/<int:fid>/inscritos/<int:iid>/excluir", methods=["POST"])
@login_required
def excluir_inscricao(fid, iid):
    ficha = ficha_do_usuario(fid)
    insc = db.session.get(Inscricao, iid)
    if not insc or insc.ficha_id != ficha.id:
        abort(404)
    pid_, cpf_, curso_, nome_ = insc.projeto_id, insc.cpf, insc.curso, insc.nome
    db.session.delete(insc)
    db.session.commit()
    recalcular_grupo(pid_, cpf_, curso_)
    flash(f"Inscrição de {nome_} removida (a vaga foi liberada).", "success")
    return redirect(url_for("inscritos", fid=fid))


# ══════════════════════════════════════════════════════════════════════════════
# CONTROLE DE LEADS (mesmas abas da planilha)
# ══════════════════════════════════════════════════════════════════════════════
ABAS_LEADS = [
    ("inscricoes", "Inscrições"), ("conferencias", "Conferências"),
    ("filtradas", "Inscrições - Filtradas"), ("matriculas", "Matrículas"),
    ("dashboard", "Dashboard"), ("portal", "Portal"),
]
EMAILS_SUSPEITOS = ("naoresponde", "nao.responde", "naotem", "teste@", "test@", "sememail", "nenhum@")
POR_PAGINA = 100
ORDEM_FAIXAS = ["Até 17", "18 a 24", "25 a 29", "30 a 39", "40 a 49", "50 a 59", "60 ou mais", "Não informado"]
SIM_NAO = {"sim": True, "nao": False}


def idade_de(nasc):
    try:
        dn = datetime.strptime(nasc or "", "%d/%m/%Y").date()
    except ValueError:
        return None
    hoje = datetime.now(TZ).date()
    return hoje.year - dn.year - ((hoje.month, hoje.day) < (dn.month, dn.day))


def faixa_etaria(idade):
    if idade is None:
        return "Não informado"
    for limite, nome in ((17, "Até 17"), (24, "18 a 24"), (29, "25 a 29"), (39, "30 a 39"),
                         (49, "40 a 49"), (59, "50 a 59")):
        if idade <= limite:
            return nome
    return "60 ou mais"


def filtros_leads():
    a = request.args
    return {k: a.get(k, "").strip() for k in
            ("ficha", "curso", "turma", "local", "obs", "mtr", "em_turma", "alocada", "bairro", "de", "ate", "q", "acesso")}


# ── Consultas (filtro e contagem no banco) ────────────────────────────────────
def base_leads(pr, f):
    q = Inscricao.query.filter(Inscricao.projeto_id == pr.id)
    if f["ficha"].isdigit():
        q = q.filter(Inscricao.ficha_id == int(f["ficha"]))
    if f["curso"]:
        q = q.filter(Inscricao.curso == f["curso"])
    if f["turma"]:
        q = q.filter(Inscricao.turma_uid == f["turma"])
    if f["local"]:
        q = q.filter(Inscricao.local == f["local"])
    if f["obs"] == "_erro":
        q = q.filter(Inscricao.obs.ilike("ERRO%"))
    elif f["obs"] == "_vazio":
        q = q.filter(or_(Inscricao.obs.is_(None), Inscricao.obs == ""))
    elif f["obs"]:
        q = q.filter(Inscricao.obs == f["obs"])
    for campo in ("mtr", "em_turma"):
        if f[campo] in SIM_NAO:
            col = getattr(Inscricao, campo)
            q = q.filter(col.is_(True) if SIM_NAO[f[campo]] else or_(col.is_(False), col.is_(None)))
    if f.get("acesso") == "sem":
        q = q.filter(or_(Inscricao.ava_login.is_(None), Inscricao.ava_login == ""))
    elif f.get("acesso") == "com":
        q = q.filter(Inscricao.ava_login.isnot(None), Inscricao.ava_login != "")
    if f["alocada"]:
        q = q.filter(Inscricao.turma == f["alocada"])
    if f["bairro"]:
        q = q.filter(Inscricao.bairro.ilike(f["bairro"]))
    de, ate = parse_iso(f["de"]), parse_iso(f["ate"])
    if de:
        q = q.filter(Inscricao.criado_em >= datetime.combine(de, datetime.min.time()))
    if ate:
        q = q.filter(Inscricao.criado_em < datetime.combine(ate + timedelta(days=1), datetime.min.time()))
    if f["q"]:
        dig = re.sub(r"\D", "", f["q"])
        if len(dig) >= 10 and not re.search(r"[A-Za-zÀ-ÿ@]", f["q"]):
            # CPF ou telefone completo: busca exata pelos índices (rápida mesmo com 1 milhão de leads)
            return q.filter(or_(Inscricao.cpf == dig, Inscricao.telefone == dig))
        termo = f"%{f['q']}%"
        cond = [Inscricao.nome.ilike(termo), Inscricao.protocolo.ilike(termo), Inscricao.email.ilike(termo),
                Inscricao.curso.ilike(termo), Inscricao.turma.ilike(termo), Inscricao.local.ilike(termo),
                Inscricao.obs.ilike(termo), Inscricao.bairro.ilike(termo)]
        if dig:
            cond += [Inscricao.cpf.like(f"%{dig}%"), Inscricao.telefone.like(f"%{dig}%")]
        q = q.filter(or_(*cond))
    return q


def query_leads(pr, f):
    """INSCRIÇÕES: por data de envio, da primeira para a última (igual à planilha)."""
    return base_leads(pr, f).order_by(Inscricao.criado_em.asc(), Inscricao.id.asc())


def q_unicos(base):
    """Igual à aba INSCRIÇÕES - FILTRADAS: uma linha por CPF + CURSO, a PRIMEIRA inscrição.
    Usa a marca "unico" (calculada na inscrição), então é rápido mesmo com 1 milhão de leads."""
    return base.filter(Inscricao.unico.is_(True))


def ordem_planilha(q):
    """Mesma ordem da planilha: por data de envio, da primeira para a última."""
    return q.order_by(Inscricao.criado_em.asc(), Inscricao.id.asc())


def q_erros_provaveis(base, pid):
    """Linhas da aba Matrículas (sem OBS) que provavelmente merecem um ERRO!.
    Cada tipo de erro é calculado separado e os resultados são juntados no fim —
    assim o banco resolve tudo em bloco, rápido mesmo com 1 milhão de leads."""
    I = Inscricao
    u = select(I.id).where(I.projeto_id == pid, I.unico.is_(True))
    pares_repetidos = (select(I.cpf.label("cpf"), I.curso.label("curso"))
                       .where(I.projeto_id == pid, I.unico.is_(False)).distinct().subquery())
    tel_compartilhado = (select(I.telefone.label("tel"))
                         .where(I.projeto_id == pid, I.unico.is_(True), I.telefone.isnot(None), I.telefone != "")
                         .group_by(I.telefone).having(func.count(func.distinct(I.cpf)) > 1).subquery())
    ano_limite = str(datetime.now(TZ).year - 18)
    ids = union(
        u.join(pares_repetidos, and_(I.cpf == pares_repetidos.c.cpf, I.curso == pares_repetidos.c.curso)),
        u.join(tel_compartilhado, I.telefone == tel_compartilhado.c.tel),
        u.where(or_(*[I.email.ilike(f"%{e}%") for e in EMAILS_SUSPEITOS])),
        u.where(func.substr(I.nascimento, 7, 4) >= ano_limite),
    )
    return (q_unicos(base).filter(or_(I.obs.is_(None), I.obs == ""))
            .filter(I.id.in_(select(ids.subquery().c[0]))))


def rotulos_conferencia(base, linhas_):
    """Motivo sugerido (com a opção de OBS correspondente) para as linhas mostradas."""
    cpfs = list({i.cpf for i in linhas_ if i.cpf})
    tels = list({i.telefone for i in linhas_ if i.telefone})
    rep_curso, por_tel = {}, {}
    if cpfs:
        rep_curso = {(c, cu): n for c, cu, n in (base.filter(Inscricao.cpf.in_(cpfs))
                     .with_entities(Inscricao.cpf, Inscricao.curso, func.count(Inscricao.id))
                     .group_by(Inscricao.cpf, Inscricao.curso).all())}
    if tels:
        por_tel = dict(base.filter(Inscricao.telefone.in_(tels))
                       .with_entities(Inscricao.telefone, func.count(func.distinct(Inscricao.cpf)))
                       .group_by(Inscricao.telefone).all())
    out = []
    for i in linhas_:
        probs = []
        n = rep_curso.get((i.cpf, i.curso), 0)
        if n > 1:
            probs.append(("bad", f"Inscreveu {n}x no mesmo curso", "ERRO! - REPETIDO"))
        if por_tel.get(i.telefone, 0) > 1:
            probs.append(("warn", "WhatsApp usado por outro CPF", "ERRO! - TELEFONE"))
        if any(e in (i.email or "").lower() for e in EMAILS_SUSPEITOS):
            probs.append(("warn", "E-mail parece falso", ""))
        idade = idade_de(i.nascimento)
        if idade is not None and idade < 18:
            probs.append(("warn", f"Menor de 18 anos ({idade})", "ERRO! IDADE -18"))
        out.append((i, probs or [("warn", "Conferir", "")]))
    return out


def paginar(q, por_pagina=POR_PAGINA):
    try:
        pag = max(1, int(request.args.get("pag", 1)))
    except ValueError:
        pag = 1
    total = None
    if request.args.get("parcial") == "1":     # rolagem infinita: o total já veio da 1ª página
        try:
            total = max(0, int(request.args.get("total", "")))
        except ValueError:
            total = None
    if total is None:
        total = q.order_by(None).count()
    paginas = max(1, -(-total // por_pagina))
    pag = min(pag, paginas)
    itens = q.limit(por_pagina).offset((pag - 1) * por_pagina).all()
    return itens, {"pag": pag, "paginas": paginas, "total": total, "por_pagina": por_pagina,
                   "de": (pag - 1) * por_pagina + 1 if total else 0,
                   "ate": min(pag * por_pagina, total)}


def turmas_do_projeto(pr):
    """uid -> dados da turma ofertada na ficha (curso, vagas...). Lê só a configuração das
    fichas — não conta inscrições (rápido mesmo com 1 milhão de leads)."""
    mapa = {}
    for f in fichas_aprovadas(pr).all():
        for t in f.turmas:
            curso = (t.get("curso") or "").strip().upper()
            codigo = (t.get("codigo") or "").strip().upper()
            try:
                vagas = int(t.get("vagas") or 0)
            except ValueError:
                vagas = 0
            mapa[t.get("uid")] = {"id": t.get("uid"), "curso": curso, "vagas": vagas, "ficha": f.nome_projeto,
                                  "turma": f"{codigo} - {curso}" if codigo else curso, "local": nome_local_turma(t)}
    return mapa


def vagas_por_curso(pr, turmas):
    """Vagas de cada curso: a soma das turmas das fichas, ou o número digitado na aba Conferências."""
    soma = {}
    for t in turmas.values():
        c = maiusculo(t["curso"])
        soma[c] = soma.get(c, 0) + (t["vagas"] or 0)
    soma.update({maiusculo(k): v for k, v in pr.vagas_cursos.items() if isinstance(v, int)})
    return soma


def ordenar(pares, top=None, normalizar=None, vazio="Não informado"):
    c = {}
    for k, v in pares:
        k = normalizar(k) if normalizar else k
        k = k if (k is not None and str(k).strip()) else vazio
        c[k] = c.get(k, 0) + v
    ordenado = sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))
    if top and len(ordenado) > top:
        resto = sum(v for _, v in ordenado[top:])
        ordenado = ordenado[:top] + [("Outros", resto)]
    return ordenado


def resumo_matriculas(base):
    """Os 4 números da planilha (Conferências / Dashboard), numa consulta só."""
    hoje = datetime.now(TZ).date()
    ini = datetime.combine(hoje, datetime.min.time())
    u = q_unicos(base).order_by(None)
    tot, mtr, em_turma, hoje_n = u.with_entities(
        func.count(Inscricao.id),
        func.sum(case((Inscricao.mtr.is_(True), 1), else_=0)),
        func.sum(case((Inscricao.em_turma.is_(True), 1), else_=0)),
        func.sum(case((Inscricao.criado_em >= ini, 1), else_=0)),
    ).one()
    return {"total": int(tot or 0), "mtr": int(mtr or 0), "em_turma": int(em_turma or 0), "hoje": int(hoje_n or 0)}


def _agregados_unicos(base):
    """Calcula as linhas da aba MATRÍCULAS uma vez (CTE) e devolve todas as contagens
    do dashboard numa única consulta: {dimensão: {valor: quantidade}}."""
    hoje = datetime.now(TZ).date()
    nasc = Inscricao.nascimento
    idade = case((nasc.like("__/__/____"), (hoje.year - cast(func.substr(nasc, 7, 4), Integer))
                  - case((func.substr(nasc, 4, 2).op("||")(func.substr(nasc, 1, 2)) > hoje.strftime("%m%d"), 1), else_=0)),
                 else_=None)
    u = q_unicos(base).with_entities(
        Inscricao.curso.label("curso"), Inscricao.local.label("local"),
        func.lower(func.trim(Inscricao.bairro)).label("bairro"), Inscricao.genero.label("genero"),
        Inscricao.como_conheceu.label("como"), Inscricao.ficha_id.label("ficha"),
        Inscricao.turma.label("alocada"), Inscricao.obs.label("obs"),
        Inscricao.mtr.label("mtr"), idade.label("idade"),
        func.date(Inscricao.criado_em).label("dia"),
    ).cte("u")
    partes = [select(literal(dim).label("dim"), cast(u.c[dim], String).label("k"), func.count().label("n"))
              .group_by(u.c[dim]) for dim in ("curso", "local", "bairro", "genero", "como", "ficha",
                                              "alocada", "obs", "idade", "dia")]
    partes.append(select(literal("mtr_curso").label("dim"), cast(u.c.curso, String), func.count())
                  .where(u.c.mtr.is_(True)).group_by(u.c.curso))
    out = {}
    for dim, k, n in db.session.execute(union_all(*partes)).all():
        out.setdefault(dim, {})[k] = n
    return out


def _pizza(itens):
    tot = sum(v for _, v in itens) or 1
    return [(k, v, round(v * 100 / tot, 1)) for k, v in itens]


def agregados_em_cache(pr, f, base):
    return em_cache(pr.id, "agregados", tuple(sorted(f.items())), lambda: _agregados_unicos(base))


def montar_dashboard(pr, f, turmas):
    base = base_leads(pr, f).order_by(None)
    ag = agregados_em_cache(pr, f, base)
    pares = lambda dim: list(ag.get(dim, {}).items())
    res = resumo_matriculas(base)

    # inscrições por data (todas as datas, como na planilha; no máximo 6 meses)
    dias = {str(k)[:10]: n for k, n in ag.get("dia", {}).items() if k}
    serie = []
    if dias:
        d = datetime.strptime(min(dias), "%Y-%m-%d").date()
        fim = datetime.strptime(max(dias), "%Y-%m-%d").date()
        if (fim - d).days > 180:
            d = fim - timedelta(days=180)
        while d <= fim:
            serie.append((d.isoformat(), dias.get(d.isoformat(), 0)))
            d += timedelta(days=1)

    faixas = {}
    for idade_, n in pares("idade"):
        k = faixa_etaria(int(idade_) if idade_ not in (None, "") else None)
        faixas[k] = faixas.get(k, 0) + n

    # vagas preenchidas por curso (✅ quando matriculados >= vagas)
    vagas = vagas_por_curso(pr, turmas)
    mtr_curso = ag.get("mtr_curso", {})
    vagas_tab = []
    for curso in sorted(set(vagas) | set(mtr_curso)):
        v, m = vagas.get(curso, 0), mtr_curso.get(curso, 0)
        vagas_tab.append({"curso": curso, "vagas": v, "mtr": m, "ok": bool(v) and m >= v,
                          "pct": min(100, round(m * 100 / v)) if v else 0})
    tot = res["total"] or 0
    pct_ = lambda n: (n * 100 / tot) if tot else 0
    return {
        "kpis": [("Leads de Hoje", res["hoje"], "📥", None), ("Total de Inscrições", res["total"], "🧾", None),
                 ("Mrt em Sistema", res["mtr"], "🎓", pct_(res["mtr"])), ("Alunos em Turma", res["em_turma"], "🏫", pct_(res["em_turma"]))],
        "por_dia": serie,
        "max_dia": max([v for _, v in serie] or [1]) or 1,
        "turmas": _pizza(ordenar(pares("alocada"), top=9, vazio="Sem turma")),
        "cursos": ordenar(pares("curso"), top=15),
        "locais": _pizza(ordenar(pares("local"), top=9)),
        "sexo": _pizza(ordenar(pares("genero"))),
        "barras": [
            ("Por faixa etária", sorted(faixas.items(), key=lambda kv: ORDEM_FAIXAS.index(kv[0]))),
            ("Por bairro", ordenar(pares("bairro"), top=10, normalizar=lambda b_: (b_ or "").title())),
            ("Como conheceu", ordenar(pares("como"), top=10)),
            ("OBS", ordenar(pares("obs"), top=12, vazio="(sem OBS)")),
        ],
        "vagas": vagas_tab,
    }


STATUS_TURMA = {"🔴": "Passou de vagas + 10", "🟡": "Lotou (até vagas + 10)", "⚪": "Ainda tem vaga", "🔘": "Sem vagas definidas"}


def status_turma(inscricoes, vagas):
    """Igual à coluna ◉ da planilha: 🔴 passou de vagas+10 · 🟡 lotou · ⚪ abaixo das vagas · 🔘 sem vagas."""
    if not vagas:
        return "🔘"
    if inscricoes > vagas + 10:
        return "🔴"
    return "⚪" if inscricoes < vagas else "🟡"


def montar_conferencias(pr, f, turmas):
    base = base_leads(pr, f).order_by(None)
    res = resumo_matriculas(base)
    meta = pr.meta_matriculas or 0
    ag = agregados_em_cache(pr, f, base)
    u = q_unicos(base)
    # cursos / turmas ofertadas / locais (como as colunas O:Q da planilha)
    combos = (u.with_entities(Inscricao.curso, Inscricao.turma, Inscricao.local, Inscricao.turma_uid,
                              func.max(Inscricao.data_inicio), func.count(Inscricao.id),
                              func.sum(case((Inscricao.mtr.is_(True), 1), else_=0)))
              .group_by(Inscricao.curso, Inscricao.turma, Inscricao.local, Inscricao.turma_uid)
              .order_by(Inscricao.curso, Inscricao.turma).all())
    vagas = vagas_por_curso(pr, turmas)
    mtr_curso = ag.get("mtr_curso", {})
    meta_leads = round(meta * 1.2) if meta else 0
    return {
        "res": res, "meta": meta, "meta_leads": meta_leads,
        "pct_meta": min(100, round(res["mtr"] * 100 / meta)) if meta else 0,
        "pct_meta_leads": min(100, round(res["total"] * 100 / meta_leads)) if meta_leads else 0,
        "alocadas": ordenar(ag.get("alocada", {}).items(), vazio="Sem turma"),
        "combos": [dict(curso=c, turma=t, local=l, inicio=ini, n=n, mtr=int(m or 0),
                        vagas=(turmas.get(uid) or {}).get("vagas") or None,
                        status=status_turma(n, (turmas.get(uid) or {}).get("vagas")))
                   for c, t, l, uid, ini, n, m in combos],
        "vagas": [{"curso": c, "vagas": vagas.get(c, 0), "mtr": mtr_curso.get(c, 0),
                   "manual": c in {maiusculo(k) for k in pr.vagas_cursos}} for c in sorted(set(vagas) | set(mtr_curso))],
        "obs": ordenar(ag.get("obs", {}).items(), vazio="(sem OBS)"),
    }


def turmas_alocadas_existentes(pr):
    """Turmas que aparecem nas inscrições do projeto (vêm da ficha)."""
    ids_fichas = db.session.query(Ficha.id).filter(Ficha.projeto_id == pr.id)
    return sorted({t for (t,) in db.session.query(Inscricao.turma)
                   .filter(Inscricao.ficha_id.in_(ids_fichas), Inscricao.turma.isnot(None),
                           Inscricao.turma != "").distinct()})


def _memoria_consultas():
    """Dá 64 MB de memória de trabalho às consultas desta requisição (o padrão do Postgres
    é 4 MB, pouco para agrupar 1 milhão de linhas)."""
    if db.engine.dialect.name == "postgresql":
        db.session.execute(text("SET LOCAL work_mem = '64MB'"))


def render_leads(pr, comp=None):
    """comp = Compartilhamento quando o acesso é por link (sem login)."""
    _memoria_consultas()
    aba = request.args.get("aba", "inscricoes")
    if aba not in dict(ABAS_LEADS):
        aba = "inscricoes"
    f = filtros_leads()
    garantir_unicos(pr)
    base = base_leads(pr, f)
    chave_f = tuple(sorted(f.items()))
    turmas = em_cache(pr.id, "turmas", None, lambda: turmas_do_projeto(pr))
    fichas = fichas_aprovadas(pr).order_by(Ficha.nome_projeto).all()

    def distintos(col):
        return em_cache(pr.id, "distintos", col.key, lambda: sorted(
            {c for (c,) in db.session.query(col).filter(Inscricao.projeto_id == pr.id).distinct() if c}), segundos=600, fixo=True)

    cursos = sorted({t["curso"] for t in turmas.values()} | set(distintos(Inscricao.curso)))
    if comp:
        link_leads = lambda **kw: url_for("leads_compartilhado", token=comp.token, **kw)
        link_csv = lambda **kw: url_for("leads_compartilhado_csv", token=comp.token, **kw)
        link_lead = lambda iid: url_for("atualizar_lead_compartilhado", token=comp.token, iid=iid)
        link_nova_obs = url_for("nova_obs_compartilhado", token=comp.token)
        link_lote = url_for("marcar_lote_compartilhado", token=comp.token)
        pode_editar = comp.permissao == "editar"
    else:
        link_leads = lambda **kw: url_for("controle_leads", pid=pr.id, **kw)
        link_csv = lambda **kw: url_for("exportar_leads_csv", pid=pr.id, **kw)
        link_lead = lambda iid: url_for("atualizar_lead", pid=pr.id, iid=iid)
        link_nova_obs = url_for("nova_obs", pid=pr.id)
        link_lote = url_for("marcar_lote", pid=pr.id)
        pode_editar = True
    ctx = dict(pr=pr, aba=aba, abas=ABAS_LEADS, f=f, fichas=fichas, cursos=cursos,
               locais=distintos(Inscricao.local), alocadas=distintos(Inscricao.turma), obs_opcoes=pr.obs_opcoes,
               turmas=sorted(turmas.items(), key=lambda kv: kv[1]["turma"]),
               total=em_cache(pr.id, "total", chave_f, lambda: base.order_by(None).count()), filtros_ativos=any(f.values()), comp=comp,
               link_leads=link_leads, link_csv=link_csv, link_lead=link_lead, pode_editar=pode_editar,
               link_nova_obs=link_nova_obs, link_lote=link_lote, generos=GENEROS, pag=None, fp=f, base_template="base_externo.html" if comp else "base.html",
               publico=None if comp else link_publico(pr), cores_dashboard=CORES_DASHBOARD,
               status_turma_legenda=list(STATUS_TURMA.items()), status_turma_legenda_d=STATUS_TURMA)
    if ctx["publico"]:
        ctx["link_publico_url"] = url_for("leads_compartilhado", token=ctx["publico"].token, _external=True)
    if aba == "inscricoes":
        ctx["leads"], ctx["pag"] = paginar(query_leads(pr, f))
    elif aba == "filtradas":
        ctx["leads"], ctx["pag"] = paginar(ordem_planilha(q_unicos(base)))
    elif aba == "matriculas":
        ctx["leads"], ctx["pag"] = paginar(ordem_planilha(q_unicos(base)))
        ctx["res"] = em_cache(pr.id, "resumo", chave_f, lambda: resumo_matriculas(base.order_by(None)))
    elif aba == "conferencias":
        ctx["conf"] = em_cache(pr.id, "conferencias", chave_f, lambda: montar_conferencias(pr, f, turmas))
        ctx["erros"] = None
        if request.args.get("erros") == "1":      # pesado: só calcula quando a pessoa pede
            ctx["fp"] = dict(f, erros="1")
            ids_erros = em_cache(pr.id, "erros", chave_f, lambda: [i for (i,) in q_erros_provaveis(base, pr.id)
                                 .with_entities(Inscricao.id).order_by(Inscricao.cpf, Inscricao.id).limit(20000).all()])
            try:
                pag_n = max(1, int(request.args.get("pag", 1)))
            except ValueError:
                pag_n = 1
            paginas = max(1, -(-len(ids_erros) // 50))
            pag_n = min(pag_n, paginas)
            fatia = ids_erros[(pag_n - 1) * 50: pag_n * 50]
            por_id = {i.id: i for i in Inscricao.query.filter(Inscricao.id.in_(fatia or [0])).all()}
            linhas_ = [por_id[i] for i in fatia if i in por_id]
            ctx["pag"] = {"pag": pag_n, "paginas": paginas, "total": len(ids_erros), "por_pagina": 50,
                          "de": (pag_n - 1) * 50 + 1 if ids_erros else 0, "ate": min(pag_n * 50, len(ids_erros))}
            ctx["erros"] = rotulos_conferencia(base, linhas_)
    elif aba == "dashboard":
        ctx["dash"] = em_cache(pr.id, "dashboard", chave_f, lambda: montar_dashboard(pr, f, turmas))
        ctx["dp"] = paleta_dashboard(pr.cor_dashboard)
    elif aba == "portal":
        matriculados = q_unicos(base).filter(Inscricao.mtr.is_(True))
        ctx["leads"], ctx["pag"] = paginar(ordem_planilha(matriculados))
        acessos, contato, pit7, pitv = matriculados.order_by(None).with_entities(
            func.sum(case((and_(Inscricao.ava_login.isnot(None), Inscricao.ava_login != ""), 1), else_=0)),
            func.sum(case((Inscricao.ava_contato.is_(True), 1), else_=0)),
            func.sum(case((Inscricao.ava_pit7.is_(True), 1), else_=0)),
            func.sum(case((Inscricao.ava_pitv.is_(True), 1), else_=0)),
        ).one()
        acessos, contato, pit7, pitv = (int(x or 0) for x in (acessos, contato, pit7, pitv))
        pct = lambda a_, b_: round(a_ * 100 / b_, 2) if b_ else 0
        ctx["funil"] = [("Acessos ao portal", acessos, None), ("1º contato", contato, pct(contato, acessos)),
                        ("PIT 7", pit7, pct(pit7, contato)), ("PIT V", pitv, pct(pitv, pit7))]
        total_mtr = em_cache(pr.id, "portal_mtr", chave_f, lambda: matriculados.order_by(None).count())
        ctx["portal"] = {"mtr": total_mtr, "sem_acesso": max(0, total_mtr - acessos) if not f.get("acesso") else None,
                         "colar_url": url_for("colar_acessos_compartilhado", token=comp.token) if comp else url_for("colar_acessos", pid=pr.id)}
    return render_template("leads.html", **ctx)


CAMPOS_BOOL = ("em_turma", "mtr", "ava_contato", "ava_pit7", "ava_pitv", "ava_visualizacao")
CAMPOS_PESSOA = ("nome", "genero", "cpf", "nascimento", "telefone", "email", "cep", "bairro", "como_conheceu",
                 "endereco_aluno", "criado_em", "local", "curso", "turma", "dias_aula", "horario", "data_inicio",
                 "encerramento", "endereco_curso")
CAMPOS_TEXTO_LIVRE = {"local": 300, "curso": 200, "turma": 300, "dias_aula": 120, "horario": 80, "endereco_curso": 500}


def validar_campo_pessoa(campo, valor):
    """Valida e normaliza um dado da pessoa. Devolve (valor_para_gravar, texto_para_mostrar)."""
    v = re.sub(r"\s+", " ", (valor or "")).strip()
    if campo == "nome":
        if len(v) < 3:
            raise ValueError("Nome muito curto.")
        return v[:120], v[:120]
    if campo == "genero":
        if v.upper() not in {g_.upper() for g_ in GENEROS}:
            raise ValueError("Escolha um gênero da lista.")
        return v, v
    if campo == "cpf":
        erro = validar_cpf(v)
        if erro:
            raise ValueError(erro)
        d = re.sub(r"\D", "", v)
        return d, fmt_cpf(d)
    if campo == "nascimento":
        try:
            datetime.strptime(v, "%d/%m/%Y")
        except ValueError:
            raise ValueError("Data de nascimento inválida. Use dd/mm/aaaa.")
        return v, v
    if campo == "telefone":
        erro = validar_telefone(v)
        if erro:
            raise ValueError(erro)
        d = re.sub(r"\D", "", v)
        return d, fmt_tel(d)
    if campo == "email":
        if not GENERIC_EMAIL_PATTERN.match(v):
            raise ValueError("E-mail inválido.")
        return v[:160], v[:160]
    if campo == "cep":
        d = re.sub(r"\D", "", v)
        if len(d) != 8:
            raise ValueError("CEP inválido. Formato: 00000-000.")
        return f"{d[:5]}-{d[5:]}", f"{d[:5]}-{d[5:]}"
    if campo == "bairro":
        if not v:
            raise ValueError("Informe o bairro.")
        return v[:80], v[:80]
    if campo == "como_conheceu":
        return v[:255], v[:255]
    if campo == "endereco_aluno":
        return v[:300] or None, v[:300]
    if campo == "criado_em":
        d = None
        for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
            try:
                d = datetime.strptime(v, fmt)
                break
            except ValueError:
                pass
        if not d:
            raise ValueError("Data inválida. Use dd/mm/aaaa hh:mm.")
        return d, d.strftime("%d/%m/%Y %H:%M")
    if campo in ("data_inicio", "encerramento"):
        if v:
            try:
                datetime.strptime(v, "%d/%m/%Y")
            except ValueError:
                raise ValueError("Data inválida. Use dd/mm/aaaa.")
        return v or None, v
    if campo == "curso":
        if not v:
            raise ValueError("Informe o curso.")
        return v[:200], v[:200]
    if campo in CAMPOS_TEXTO_LIVRE:
        return v[:CAMPOS_TEXTO_LIVRE[campo]] or None, v[:CAMPOS_TEXTO_LIVRE[campo]]
    raise ValueError("Campo não pode ser editado.")


def salvar_lead(pr, iid):
    insc = db.session.get(Inscricao, iid)
    if not insc or insc.projeto_id != pr.id:
        abort(404)
    fm = request.form
    for campo in CAMPOS_PESSOA:
        if campo in fm:
            try:
                gravar, exibir = validar_campo_pessoa(campo, fm.get(campo))
            except ValueError as exc:
                return {"ok": False, "erro": str(exc)}, 400
            antigo_cpf, antigo_curso = insc.cpf, insc.curso
            setattr(insc, campo, gravar)
            insc.status_em = agora()
            db.session.commit()
            if campo == "cpf" and antigo_cpf != gravar:
                recalcular_grupo(insc.projeto_id, antigo_cpf, insc.curso)
                recalcular_grupo(insc.projeto_id, gravar, insc.curso)
            if campo == "curso" and antigo_curso != insc.curso:      # muda o par CPF + curso das Filtradas
                recalcular_grupo(insc.projeto_id, insc.cpf, antigo_curso)
                recalcular_grupo(insc.projeto_id, insc.cpf, insc.curso)
            if campo == "turma":                                     # turma diferente = outra linha nas Filtradas
                recalcular_grupo(insc.projeto_id, insc.cpf, insc.curso)
            if campo in CAMPOS_MAIUSCULOS:
                gravar = exibir = getattr(insc, campo)
            invalidar_cache(pr.id)
            return {"ok": True, "valor": gravar, "exibir": exibir}
    if "obs" in fm:
        v = fm.get("obs", "").strip()
        insc.obs = v if v in pr.obs_opcoes else None
    for campo in CAMPOS_BOOL:
        if campo in fm:
            setattr(insc, campo, fm.get(campo) in ("1", "true", "on", "sim"))
    resposta = {"ok": True}
    for campo in ("ava_login", "ava_senha"):
        if campo in fm:
            valor = fm.get(campo, "").strip()
            achados = ler_mensagens_app(valor)
            if achados:      # colou a mensagem do APP inteira: separa login e senha sozinho
                insc.ava_login, insc.ava_senha = achados[0][0][:120], achados[0][1][:120]
                resposta.update(preenchido=True, ava_login=insc.ava_login, ava_senha=insc.ava_senha)
            else:
                setattr(insc, campo, valor[:120] or None)
            if insc.ava_login and not insc.ava_em:
                insc.ava_em = agora()
    for campo in ("ava_frequencia", "ava_horas"):
        if campo in fm:
            setattr(insc, campo, fm.get(campo, "").strip()[:20] or None)
    insc.status_em = agora()
    db.session.commit()
    invalidar_cache(pr.id)
    return resposta


def adicionar_obs(pr):
    """Adiciona uma observação nova à lista da coluna OBS do projeto."""
    nome = re.sub(r"\s+", " ", request.form.get("nome", "")).strip()[:60]
    if len(nome) < 2:
        return {"ok": False, "erro": "Digite a observação (pelo menos 2 letras)."}, 400
    existente = next((o for o in pr.obs_opcoes if o.lower() == nome.lower()), None)
    if existente:
        return {"ok": True, "nome": existente, "nova": False}
    pr.obs_extras_json = json.dumps(pr.obs_extras + [nome], ensure_ascii=False)
    db.session.commit()
    invalidar_cache(pr.id)
    return {"ok": True, "nome": nome, "nova": True}


@app.route("/p/<int:pid>/obs", methods=["POST"])
@login_required
def nova_obs(pid):
    return adicionar_obs(projeto_ou_404(pid))


@app.route("/c/<token>/obs", methods=["POST"])
def nova_obs_compartilhado(token):
    c = compartilhamento_ou_404(token)
    if c.permissao != "editar":
        abort(403)
    return adicionar_obs(c.projeto)


@app.route("/p/<int:pid>/cor-dashboard", methods=["POST"])
@login_required
def salvar_cor_dashboard(pid):
    pr = projeto_ou_404(pid)
    cor = (request.form.get("cor") or request.form.get("cor_livre") or "").strip().lower()
    if request.form.get("acao") == "padrao":
        pr.cor_dashboard = None
    elif re.fullmatch(r"#[0-9a-f]{6}", cor):
        pr.cor_dashboard = cor
    db.session.commit()
    invalidar_cache(pr.id)
    flash("Cor do Dashboard salva.", "success")
    return redirect(url_for("controle_leads", pid=pid, aba="dashboard"))


@app.route("/p/<int:pid>/conferencias", methods=["POST"])
@login_required
def salvar_conferencias(pid):
    """Meta de matrículas e vagas por curso (aba Conferências)."""
    pr = projeto_ou_404(pid)
    meta = request.form.get("meta_matriculas", "").strip()
    pr.meta_matriculas = int(meta) if meta.isdigit() else None
    vagas = {}
    for curso, valor in zip(request.form.getlist("vaga_curso[]"), request.form.getlist("vaga_valor[]")):
        if curso and valor.strip().isdigit():
            vagas[curso] = int(valor)
    pr.vagas_cursos_json = json.dumps(vagas, ensure_ascii=False)
    db.session.commit()
    invalidar_cache(pr.id)
    flash("Meta e vagas salvas.", "success")
    return redirect(url_for("controle_leads", pid=pid, aba="conferencias"))


# ══════════════════════════════════════════════════════════════════════════════
# ENDPOINT — receber leads de uma planilha/sistema externo (cai na aba INSCRIÇÕES)
# ══════════════════════════════════════════════════════════════════════════════
# (chave, nome da coluna na plataforma, tamanho máximo, exemplo)
COLUNAS_API = [
    ("data", "Data da inscrição", None, "25/11/2026 14:30:00"),
    ("nome", "Nome", 120, "Maria da Silva"),
    ("genero", "Gênero", 40, "Feminino"),
    ("cpf", "CPF", 11, "123.456.789-09"),
    ("nascimento", "Nascimento", 10, "15/03/2001"),
    ("telefone", "WhatsApp", 11, "(85) 98888-7777"),
    ("email", "E-mail", 160, "maria@email.com"),
    ("cep", "CEP", 9, "60000-000"),
    ("bairro", "Bairro", 80, "Centro"),
    ("curso", "Curso", 200, "ASSISTENTE ADMINISTRATIVO"),
    ("local", "Local do curso", 300, "Escola X"),
    ("turma", "Turma", 300, "26/ASAD 01"),
    ("dias_aula", "Dias de aula", 120, "Segunda a Sexta"),
    ("horario", "Horário", 80, "13h às 17h"),
    ("data_inicio", "Data de início", 10, "01/12/2026"),
    ("encerramento", "Encerramento", 10, "20/02/2027"),
    ("endereco_curso", "Endereço do curso", None, "Rua Y, 100"),
    ("como_conheceu", "Como conheceu", 255, "Instagram"),
    ("endereco_aluno", "Endereço do aluno", None, "Rua A, 10 - Centro"),
    ("obs", "OBS", 60, "ERRO! - CPF"),
    ("em_turma", "Em turma", None, "SIM / VERDADEIRO / X"),
    ("mtr", "MTR (matriculado)", None, "SIM / VERDADEIRO / X"),
    ("ava_login", "Login do AVA", 120, "(85) 98888-7777"),
    ("ava_senha", "Senha do AVA", 120, "5JKJRW"),
    ("ava_visualizacao", "Visualização (AVA)", None, "SIM / VERDADEIRO / X"),
    ("ava_frequencia", "Frequência (AVA)", 20, "75%"),
    ("ava_horas", "Horas EAD", 20, "12h"),
    ("protocolo", "Protocolo", 40, "(opcional — se repetir, o lead não entra 2x)"),
]
CAMPOS_SIM_NAO = ("em_turma", "mtr", "ava_visualizacao")
COLUNAS_API_NOMES = {k: n for k, n, _t, _e in COLUNAS_API}
MAX_LEADS_POR_ENVIO = 2000


def _chave_coluna(txt):
    """'WhatsApp / Telefone' → 'whatsapp_telefone' (sem acento, minúsculo)."""
    txt = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", txt.lower()).strip("_")


def mapa_colunas(pr):
    """Nome que pode chegar → coluna da plataforma. Aceita a chave, o nome da coluna, apelidos comuns
    e os nomes da planilha externa que a equipe cadastrou (vários separados por vírgula)."""
    mapa = {"whatsapp": "telefone", "celular": "telefone", "fone": "telefone", "sexo": "genero",
            "data_de_nascimento": "nascimento", "data_nascimento": "nascimento", "e_mail": "email",
            "data_hora": "data", "carimbo_de_data_hora": "data", "timestamp": "data",
            "data_envio": "data", "data_de_inscricao": "data", "contato": "telefone", "bairro_aluno": "bairro",
            "endereco_aluno": "endereco_aluno", "local_do_curso": "local", "matr": "mtr", "matriculado": "mtr",
            "login": "ava_login", "senha": "ava_senha", "aluno": "nome", "inicio": "data_inicio",
            "data_de_inicio": "data_inicio", "endereco_do_curso": "endereco_curso",
            "visualizacao": "ava_visualizacao", "frequencia": "ava_frequencia", "horas_ead": "ava_horas"}
    for chave, nome, _t, _e in COLUNAS_API:
        mapa[_chave_coluna(chave)] = chave
        mapa[_chave_coluna(nome)] = chave
    for chave, externos in pr.api_mapa.items():   # o que a equipe cadastrou sempre vence
        if chave in COLUNAS_API_NOMES:
            for ext in externos.split(","):
                if _chave_coluna(ext):
                    mapa[_chave_coluna(ext)] = chave
    return mapa


def _ler_data(v):
    if isinstance(v, datetime):
        return v
    v = (str(v) if v is not None else "").strip()
    if re.fullmatch(r"\d{5}(\.\d+)?", v) and 20000 < float(v) < 80000:     # número de série do Excel
        return datetime(1899, 12, 30) + timedelta(days=float(v))
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(v[:19], fmt)
        except ValueError:
            pass
    return None


def _ler_dia(v):
    """Datas curtas (nascimento, início...) ficam no formato dd/mm/aaaa, igual às fichas."""
    d = _ler_data(v)
    return d.strftime("%d/%m/%Y") if d else str(v or "").strip()[:10]


def _sim(v):
    return _chave_coluna(v) in ("1", "sim", "s", "x", "true", "verdadeiro", "v", "ok", "yes", "y", "mtr", "matriculado")


def _texto_celula(v):
    """Valor de célula de Excel/CSV em texto (CPF 22852397773.0 → 22852397773)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "SIM" if v else ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime):
        return v.strftime("%d/%m/%Y %H:%M:%S") if (v.hour or v.minute or v.second) else v.strftime("%d/%m/%Y")
    if isinstance(v, date):
        return v.strftime("%d/%m/%Y")
    return str(v)


def lead_externo(pr, bruto, mapa, momento, origem):
    """Converte 1 linha recebida (endpoint ou importação) em Inscricao — sem limpeza:
    entra do jeito que veio e as repetidas são tiradas só nas FILTRADAS."""
    dados = {}
    for k, v in bruto.items():
        col = mapa.get(_chave_coluna(k))
        t = re.sub(r"\s+", " ", _texto_celula(v)).strip()
        if col and t and col not in dados:
            dados[col] = t
    if not any(dados.get(c) for c in ("nome", "cpf", "telefone", "email")):
        raise ValueError("linha sem nome, CPF, WhatsApp ou e-mail")
    for c in ("cpf", "telefone"):
        if c in dados:
            dados[c] = re.sub(r"\D", "", dados[c])
    if dados.get("cpf") and len(dados["cpf"]) < 11:
        dados["cpf"] = dados["cpf"].zfill(11)           # planilha costuma comer o zero da frente
    if len(dados.get("telefone", "")) > 11 and dados["telefone"].startswith("55"):
        dados["telefone"] = dados["telefone"][2:]       # +55
    if "cep" in dados:
        dig = re.sub(r"\D", "", dados["cep"])
        if 0 < len(dig) <= 8:
            dig = dig.zfill(8)
            dados["cep"] = f"{dig[:5]}-{dig[5:]}"
    for c in ("nascimento", "data_inicio", "encerramento"):
        if c in dados:
            dados[c] = _ler_dia(dados[c])
    criado = _ler_data(dados.pop("data", "")) or momento
    protocolo = dados.pop("protocolo", "")[:40] or ("EXT-" + momento.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:12].upper())
    bools = {c: _sim(dados.pop(c)) for c in CAMPOS_SIM_NAO if c in dados}
    for chave, _n, tam, _e in COLUNAS_API:
        if tam and chave in dados:
            dados[chave] = dados[chave][:tam]
    if dados.get("ava_login"):
        dados["ava_em"] = criado
    return Inscricao(protocolo=protocolo, projeto_id=pr.id, unico=None, origem=origem,
                     criado_em=criado, status="novo", em_turma=bools.get("em_turma", False),
                     mtr=bools.get("mtr", False), ava_visualizacao=bools.get("ava_visualizacao", False), **dados)


def gravar_leads(pr, linhas_, mapa, origem, protocolos=None, linha_inicial=1):
    """Grava várias linhas na aba INSCRIÇÕES do projeto. Usado pelo endpoint e pela importação.
    `protocolos`: conjunto compartilhado entre partes de uma mesma importação grande."""
    momento = agora()
    novos, erros = [], []
    protocolos = set() if protocolos is None else protocolos
    for n, bruto in enumerate(linhas_, start=linha_inicial):
        if not isinstance(bruto, dict):
            erros.append({"linha": n, "erro": "cada lead precisa ser um objeto {coluna: valor}"})
            continue
        try:
            insc = lead_externo(pr, bruto, mapa, momento, origem)
        except ValueError as exc:
            erros.append({"linha": n, "erro": str(exc)})
            continue
        if insc.protocolo in protocolos:     # mesmo protocolo repetido no arquivo: entra também (INSCRIÇÕES recebe tudo)
            k = 2
            while f"{insc.protocolo[:34]}-{k}" in protocolos:
                k += 1
            insc.protocolo = f"{insc.protocolo[:34]}-{k}"
        protocolos.add(insc.protocolo)
        novos.append((n, insc))
    # protocolo já existente = esse lead já entrou antes (reenvio) → não duplica
    ja, lista = set(), list(protocolos)
    for i in range(0, len(lista), 500):
        ja |= {p for (p,) in db.session.query(Inscricao.protocolo).filter(Inscricao.protocolo.in_(lista[i:i + 500]))}
    ignorados = [{"linha": n, "protocolo": i.protocolo} for n, i in novos if i.protocolo in ja]
    novos = [i for _n, i in novos if i.protocolo not in ja]
    obs_novas = sorted({i.obs for i in novos if i.obs} - set(pr.obs_opcoes))
    if obs_novas:     # OBS que vieram de fora entram na lista do projeto
        pr.obs_extras_json = json.dumps(pr.obs_extras + obs_novas, ensure_ascii=False)
    for i in range(0, len(novos), 1000):
        db.session.add_all(novos[i:i + 1000])
        db.session.flush()
    if novos:
        if origem == "endpoint":
            pr.api_ultimo_em = momento
            pr.api_total = (pr.api_total or 0) + len(novos)
    db.session.commit()
    if novos:
        if len(novos) <= 50:
            for cpf, curso in {(i.cpf, i.curso) for i in novos}:
                if cpf and curso is not None:
                    recalcular_grupo(pr.id, cpf, curso)
            db.session.query(Inscricao).filter(Inscricao.id.in_([i.id for i in novos]), Inscricao.unico.is_(None)) \
                .update({"unico": False}, synchronize_session=False)
            db.session.commit()
        else:
            agendar_recalculo(pr.id)
        invalidar_cache(pr.id)
    return {"recebidos": len(novos), "ja_existiam": len(ignorados), "com_erro": len(erros),
            "erros": erros[:200], "ignorados": ignorados[:200]}


@app.route("/api/leads/<token>", methods=["GET", "POST"])
def receber_leads(token):
    pr = Projeto.query.filter_by(api_token=token).first() if token else None
    if not pr:
        return {"ok": False, "erro": "Endpoint inválido ou desativado."}, 404
    if request.method == "GET":     # teste rápido no navegador (não recebe dados por GET)
        return {"ok": True, "projeto": pr.nome, "como_enviar": "POST com JSON: um lead {...}, uma lista [{...}] ou {\"leads\": [...]}",
                "colunas": {k: n for k, n, _t, _e in COLUNAS_API}}
    corpo = request.get_json(silent=True)
    if corpo is None:
        corpo = request.form.to_dict() if request.form else None
    if isinstance(corpo, dict) and isinstance(corpo.get("leads"), list):
        corpo = corpo["leads"]
    if isinstance(corpo, dict):
        corpo = [corpo]
    if not isinstance(corpo, list) or not corpo:
        return {"ok": False, "erro": "Envie JSON: um lead {...}, uma lista [{...}] ou {\"leads\": [...]}"}, 400
    if len(corpo) > MAX_LEADS_POR_ENVIO:
        return {"ok": False, "erro": f"Máximo de {MAX_LEADS_POR_ENVIO} leads por envio. Divida em partes."}, 413
    res = gravar_leads(pr, corpo, mapa_colunas(pr), "endpoint")
    ok_ = bool(res["recebidos"] or res["ja_existiam"] or not res["com_erro"])
    return dict(ok=True, **res), (200 if ok_ else 400)


SCRIPT_PLANILHA = r"""// Fichly — envia as linhas desta aba para o Controle de leads ({projeto})
// 1) Na planilha: Extensões → Apps Script → cole tudo isto → Salvar.
// 2) Rode "enviarLeads" uma vez e autorize.
// 3) (Opcional) Acionadores → Adicionar → enviarLeads → baseado no tempo → a cada 5 minutos.
// A 1ª linha precisa ser o cabeçalho. A coluna "FICHLY" é criada sozinha e marca o que já foi enviado.
const ENDPOINT = "{endpoint}";
const ABA = "";            // nome da aba; vazio = aba ativa

function enviarLeads() {{
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const aba = ABA ? ss.getSheetByName(ABA) : ss.getActiveSheet();
  const valores = aba.getDataRange().getDisplayValues();
  if (valores.length < 2) return;
  const cab = valores[0];
  let colFichly = cab.indexOf("FICHLY");
  if (colFichly < 0) {{ colFichly = cab.length; aba.getRange(1, colFichly + 1).setValue("FICHLY"); }}
  let pendentes = [];
  for (let r = 1; r < valores.length; r++) {{
    if (valores[r][colFichly]) continue;
    if (valores[r].every(v => v === "")) continue;
    const lead = {{}};
    cab.forEach((c, i) => {{ if (c && i !== colFichly) lead[c] = valores[r][i]; }});
    pendentes.push({{ linha: r + 1, lead }});
  }}
  for (let i = 0; i < pendentes.length; i += 500) {{
    const lote = pendentes.slice(i, i + 500);
    const resp = UrlFetchApp.fetch(ENDPOINT, {{
      method: "post", contentType: "application/json", muteHttpExceptions: true,
      payload: JSON.stringify({{ leads: lote.map(p => p.lead) }})
    }});
    const res = JSON.parse(resp.getContentText() || "{{}}");
    const comErro = {{}};
    (res.erros || []).forEach(e => comErro[e.linha] = e.erro);
    lote.forEach((p, j) => {{
      const msg = comErro[j + 1] ? "ERRO: " + comErro[j + 1] : (res.ok ? "ENVIADO " + new Date().toLocaleString("pt-BR") : "");
      if (msg) aba.getRange(p.linha, colFichly + 1).setValue(msg);
    }});
  }}
}}
"""


def _gerar_token_api():
    return "lk_" + secrets.token_urlsafe(30)


@app.route("/p/<int:pid>/endpoint", methods=["GET", "POST"])
@login_required
def endpoint_leads(pid):
    pr = projeto_ou_404(pid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "ativar" or acao == "trocar":
            pr.api_token = _gerar_token_api()
            flash("Endpoint ativado." if acao == "ativar" else
                  "Novo endereço gerado. O antigo parou de funcionar — atualize na planilha externa.", "success")
        elif acao == "desativar":
            pr.api_token = None
            flash("Endpoint desativado. Nada mais entra por ele.", "success")
        elif acao == "mapa":
            mapa = {}
            for chave in COLUNAS_API_NOMES:
                v = re.sub(r"\s+", " ", request.form.get(f"col_{chave}", "")).strip()[:300]
                if v:
                    mapa[chave] = v
            pr.api_mapa_json = json.dumps(mapa, ensure_ascii=False)
            flash("Colunas salvas. Os próximos leads já chegam na coluna certa.", "success")
        db.session.commit()
        return redirect(url_for("endpoint_leads", pid=pr.id))
    url = url_for("receber_leads", token=pr.api_token, _external=True) if pr.api_token else None
    return render_template("endpoint.html", pr=pr, url=url, colunas=COLUNAS_API, mapa=pr.api_mapa,
                           script=SCRIPT_PLANILHA.format(projeto=pr.nome, endpoint=url) if url else "")


# ══════════════════════════════════════════════════════════════════════════════
# PORTAL (AVA) — colar as mensagens do APP: "Use o celular "(85) 9..." e a senha "5JKJRW""
# ══════════════════════════════════════════════════════════════════════════════
RE_MSG_APP = re.compile(r'celular\s*[\"“”\']\s*([^\"“”\']+?)\s*[\"“”\']\s*e\s+(?:a\s+)?senha\s*[\"“”\']\s*([^\"“”\']+?)\s*[\"“”\']', re.I)


def ler_mensagens_app(texto):
    """[(login, senha), ...] de todas as mensagens "Cadastro no APP ... celular "X" e a senha "Y"..."."""
    return [(a.strip(), b.strip()) for a, b in RE_MSG_APP.findall(texto or "") if a.strip() and b.strip()]


def colar_acessos_projeto(pr):
    achados = ler_mensagens_app(request.form.get("mensagens", ""))
    if not achados:
        flash("Nenhuma mensagem do APP encontrada. Cole o texto “Cadastro no APP… Use o celular \"…\" e a senha \"…\"”.", "error")
        return
    preenchidos, iguais, nao_achados = 0, 0, []
    for login, senha in achados:
        tel = re.sub(r"\D", "", login)
        tel = tel[2:] if len(tel) > 11 and tel.startswith("55") else tel
        alunos = (Inscricao.query.filter(Inscricao.projeto_id == pr.id, Inscricao.mtr.is_(True),
                                         Inscricao.telefone == tel).order_by(Inscricao.id).all()) if tel else []
        if not alunos:
            nao_achados.append(login)
            continue
        for a in alunos:
            if a.ava_login == login and a.ava_senha == senha:
                iguais += 1
                continue
            a.ava_login, a.ava_senha = login[:120], senha[:120]
            a.ava_em = a.ava_em or agora()
            preenchidos += 1
    db.session.commit()
    invalidar_cache(pr.id)
    partes = [f"{preenchidos} acesso(s) preenchido(s)"]
    if iguais:
        partes.append(f"{iguais} já estavam iguais")
    if nao_achados:
        partes.append(f"{len(nao_achados)} celular(es) sem aluno com MTR: " + ", ".join(nao_achados[:15])
                      + (" …" if len(nao_achados) > 15 else ""))
    flash(" · ".join(partes) + ".", "success" if preenchidos or iguais else "error")


@app.route("/p/<int:pid>/portal/colar", methods=["POST"])
@login_required
def colar_acessos(pid):
    pr = projeto_ou_404(pid)
    colar_acessos_projeto(pr)
    return redirect(url_for("controle_leads", pid=pr.id, aba="portal"))


@app.route("/c/<token>/portal/colar", methods=["POST"])
def colar_acessos_compartilhado(token):
    comp = compartilhamento_ou_404(token)
    if comp.permissao != "editar":
        abort(403)
    colar_acessos_projeto(comp.projeto)
    return redirect(url_for("leads_compartilhado", token=token, aba="portal"))


# ══════════════════════════════════════════════════════════════════════════════
# IMPORTAR leads de Excel (.xlsx) ou CSV — basta as colunas baterem
# ══════════════════════════════════════════════════════════════════════════════
PASTA_IMPORTACAO = os.path.join(tempfile.gettempdir(), "fichly_importacao")
MAX_LINHAS_IMPORTACAO = 200_000


def _abrir_csv(caminho):
    bruto = open(caminho, "rb").read()
    for cod in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            texto = bruto.decode(cod)
            break
        except UnicodeDecodeError:
            continue
    amostra = texto[:20000]
    try:
        delim = csv.Sniffer().sniff(amostra, delimiters=";,\t|").delimiter
    except csv.Error:
        delim = ";" if amostra.count(";") > amostra.count(",") else ","
    return list(csv.reader(io.StringIO(texto), delimiter=delim))


def ler_arquivo_importacao(caminho, aba=None, limite=None):
    """Devolve (abas, aba_escolhida, linhas_brutas) — linhas como listas de valores."""
    if caminho.lower().endswith(".csv") or caminho.lower().endswith(".txt"):
        linhas_ = _abrir_csv(caminho)
        return ["CSV"], "CSV", linhas_[:limite] if limite else linhas_
    import openpyxl
    wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
    try:
        abas = [ws.title for ws in wb.worksheets if getattr(ws, "sheet_state", "visible") == "visible"] or wb.sheetnames
        aba = aba if aba in wb.sheetnames else abas[0]
        linhas_ = []
        for row in wb[aba].iter_rows(values_only=True):
            linhas_.append(list(row))
            if limite and len(linhas_) >= limite:
                break
        return abas, aba, linhas_
    finally:
        wb.close()


def achar_cabecalho(linhas_, mapa):
    """A linha do cabeçalho é a 1ª (entre as 30 primeiras) com 2+ colunas que a plataforma conhece."""
    melhor, idx = 0, 0
    for i, row in enumerate(linhas_[:30]):
        n = sum(1 for v in row if _chave_coluna(_texto_celula(v)) in mapa)
        if n >= 2 and n > melhor:
            melhor, idx = n, i
            if n >= 4:
                break
    return idx


def _sessao_importacao(pid):
    info = session.get(f"imp:{pid}")
    if not info or not os.path.exists(info.get("arq", "")):
        return None
    return info


def preparar_previa(pr, info, aba=None):
    mapa = mapa_colunas(pr)
    abas, aba, linhas_ = ler_arquivo_importacao(info["arq"], aba, limite=60)
    if not linhas_:
        return None
    ic = achar_cabecalho(linhas_, mapa)
    cab = [_texto_celula(v).strip() for v in linhas_[ic]]
    usados, colunas = set(), []
    sim_nao = {"sim", "true", "false", "verdadeiro", "falso", "x"}
    for j, nome in enumerate(cab):
        chave = mapa.get(_chave_coluna(nome), "")
        valores = [r[j] for r in linhas_[ic + 1:ic + 40] if j < len(r) and r[j] not in (None, "")]
        if chave == "turma" and valores and all(isinstance(v, bool) or _chave_coluna(v) in sim_nao for v in valores):
            chave = "em_turma"       # coluna TURMA de caixinhas (☑ em turma), como na aba de matrículas
        if chave in usados:          # 2 colunas com o mesmo nome → a 2ª começa ignorada
            chave = ""
        if chave:
            usados.add(chave)
        exemplos = [_texto_celula(v) for v in valores[:3] if _texto_celula(v).strip()]
        if nome or exemplos:
            colunas.append({"idx": j, "nome": nome or f"(coluna {j + 1})", "chave": chave, "exemplos": exemplos[:2]})
    return {"abas": abas, "aba": aba, "linha_cab": ic + 1, "colunas": colunas,
            "reconhecidas": sum(1 for c in colunas if c["chave"]),
            "amostra": [[_texto_celula(v) for v in r] for r in linhas_[ic + 1:ic + 6]]}


EXECUTOR_IMPORTACAO = ThreadPoolExecutor(max_workers=1, thread_name_prefix="importacao")
PARTE_IMPORTACAO = 2000


def _rodar_importacao(job_id, pid, arquivo, aba, ic, escolha):
    """Lê a planilha e grava em partes de 2.000 linhas, atualizando o progresso."""
    with app.app_context():
        job = db.session.get(Importacao, job_id)
        try:
            _abas, aba, linhas_ = ler_arquivo_importacao(arquivo, aba, limite=MAX_LINHAS_IMPORTACAO + 40)
            dados = []
            for row in linhas_[ic + 1:]:
                d = {chave: row[j] for j, chave in escolha.items() if j < len(row)}
                if any(_texto_celula(v).strip() for v in d.values()):
                    dados.append(d)
            del linhas_
            if len(dados) > MAX_LINHAS_IMPORTACAO:
                raise ValueError(f"o arquivo tem mais de {MAX_LINHAS_IMPORTACAO:,} linhas — divida em partes".replace(",", "."))
            job.status, job.total = "gravando", len(dados)
            db.session.commit()
            pr = db.session.get(Projeto, pid)
            protocolos, erros = set(), []
            mapa = {k: k for k in COLUNAS_API_NOMES}
            for ini in range(0, len(dados), PARTE_IMPORTACAO):
                res = gravar_leads(pr, dados[ini:ini + PARTE_IMPORTACAO], mapa, "importacao",
                                   protocolos=protocolos, linha_inicial=ini + 1)
                job = db.session.get(Importacao, job_id)
                job.feitas = min(len(dados), ini + PARTE_IMPORTACAO)
                job.recebidos += res["recebidos"]
                job.ja_existiam += res["ja_existiam"]
                job.com_erro += res["com_erro"]
                erros += res["erros"][:30 - len(erros)] if len(erros) < 30 else []
                job.atualizado_em = agora()
                db.session.commit()
            job.erros_json = json.dumps(erros, ensure_ascii=False)
            job.status, job.atualizado_em = "pronto", agora()
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            job = db.session.get(Importacao, job_id)
            job.status, job.mensagem = "erro", str(exc)[:500] or type(exc).__name__
            db.session.commit()
            print(f"[Fichly] importação {job_id} falhou: {exc}", flush=True)
        finally:
            try:
                os.remove(arquivo)
            except OSError:
                pass
            db.session.remove()


@app.route("/p/<int:pid>/importar/status/<int:jid>")
@login_required
def importar_status(pid, jid):
    projeto_ou_404(pid)
    job = db.session.get(Importacao, jid)
    if not job or job.projeto_id != pid:
        abort(404)
    parado = job.status in ("lendo", "gravando") and job.atualizado_em and agora() - job.atualizado_em > timedelta(minutes=10)
    return {"status": "erro" if parado else job.status, "total": job.total, "feitas": job.feitas,
            "recebidos": job.recebidos, "ja_existiam": job.ja_existiam, "com_erro": job.com_erro,
            "mensagem": "a importação parou (o servidor reiniciou). Importe de novo — o que já entrou não duplica se tiver Protocolo."
            if parado else job.mensagem}


@app.route("/p/<int:pid>/importar", methods=["GET", "POST"])
@login_required
def importar_leads(pid):
    pr = projeto_ou_404(pid)
    info = _sessao_importacao(pid)
    if request.method == "POST":
        acao = request.form.get("acao", "enviar")
        if acao == "cancelar":
            if info:
                try:
                    os.remove(info["arq"])
                except OSError:
                    pass
            session.pop(f"imp:{pid}", None)
            return redirect(url_for("importar_leads", pid=pid))
        if acao == "enviar":
            arq = request.files.get("arquivo")
            nome = (arq.filename or "") if arq else ""
            ext = os.path.splitext(nome.lower())[1]
            if ext not in (".xlsx", ".xlsm", ".csv", ".txt"):
                flash("Envie um arquivo Excel (.xlsx) ou CSV. Se for .xls antigo, abra no Excel e salve como .xlsx.", "error")
                return redirect(url_for("importar_leads", pid=pid))
            os.makedirs(PASTA_IMPORTACAO, exist_ok=True)
            destino = os.path.join(PASTA_IMPORTACAO, f"{pid}-{uuid.uuid4().hex}{ext}")
            arq.save(destino)
            try:
                ler_arquivo_importacao(destino, limite=2)
            except Exception:
                os.remove(destino)
                flash("Não consegui abrir esse arquivo. Confira se é um Excel (.xlsx) ou CSV válido.", "error")
                return redirect(url_for("importar_leads", pid=pid))
            session[f"imp:{pid}"] = {"arq": destino, "nome": nome[:120]}
            return redirect(url_for("importar_leads", pid=pid))
        if acao == "confirmar" and info:
            aba = request.form.get("aba") or None
            try:
                ic = max(0, int(request.form.get("linha_cab", "1")) - 1)
            except ValueError:
                ic = 0
            escolha = {}
            for k, v in request.form.items():
                if k.startswith("col_") and v in COLUNAS_API_NOMES:
                    try:
                        escolha[int(k[4:])] = v
                    except ValueError:
                        pass
            if not escolha:
                flash("Escolha pelo menos uma coluna para importar.", "error")
                return redirect(url_for("importar_leads", pid=pid, aba=aba or ""))
            job = Importacao(projeto_id=pr.id, nome=info["nome"], status="lendo")
            db.session.add(job)
            db.session.commit()
            session.pop(f"imp:{pid}", None)
            session[f"imp_job:{pid}"] = job.id
            EXECUTOR_IMPORTACAO.submit(_rodar_importacao, job.id, pr.id, info["arq"], aba, ic, escolha)
            return redirect(url_for("importar_leads", pid=pid))
        return redirect(url_for("importar_leads", pid=pid))
    previa = None
    if info:
        try:
            previa = preparar_previa(pr, info, request.args.get("aba"))
        except Exception:
            previa = None
        if not previa:
            flash("O arquivo está vazio ou não pôde ser lido.", "error")
            session.pop(f"imp:{pid}", None)
            info = None
    return render_template("importar.html", pr=pr, info=info, previa=previa, colunas=COLUNAS_API,
                           job=_job_importacao(pid))


def _job_importacao(pid):
    """Importação em andamento (ou a última que terminou) desta sessão."""
    jid = session.get(f"imp_job:{pid}")
    job = db.session.get(Importacao, jid) if jid else None
    if job and job.status in ("pronto", "erro"):
        session.pop(f"imp_job:{pid}", None)     # mostra o resultado uma vez
    if job:
        job.erros = json.loads(job.erros_json or "[]")
    return job


@app.route("/p/<int:pid>/importar/modelo.csv")
@login_required
def modelo_importacao(pid):
    projeto_ou_404(pid)
    cab = [n for _k, n, _t, _e in COLUNAS_API if _k not in ("protocolo",)]
    ex = [e if not e.startswith("(") else "" for _k, _n, _t, e in COLUNAS_API if _k not in ("protocolo",)]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(cab)
    w.writerow(ex)
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=modelo-importacao-fichly.csv"})


@app.route("/p/<int:pid>/leads")
@login_required
def controle_leads(pid):
    return render_leads(projeto_ou_404(pid))


@app.route("/p/<int:pid>/leads/<int:iid>", methods=["POST"])
@login_required
def atualizar_lead(pid, iid):
    return salvar_lead(projeto_ou_404(pid), iid)


# ── Compartilhar o Controle de leads ─────────────────────────────────────────
@app.route("/p/<int:pid>/compartilhar", methods=["GET", "POST"])
@login_required
def compartilhar_leads(pid):
    pr = projeto_ou_404(pid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "criar":
            nome = request.form.get("nome", "").strip()[:120]
            perm = request.form.get("permissao")
            if len(nome) < 2:
                flash("Diga para quem é o link (ex.: Maria - coordenação).", "error")
            else:
                c = Compartilhamento(projeto_id=pr.id, token=secrets.token_urlsafe(18), nome=nome,
                                     permissao="editar" if perm == "editar" else "ver", criado_por=g.user.nome)
                db.session.add(c)
                db.session.commit()
                flash(f"Link criado para {nome}. Copie e envie abaixo.", "success")
        else:
            c = db.session.get(Compartilhamento, int(request.form.get("cid") or 0))
            if not c or c.projeto_id != pr.id or c.publico:
                abort(404)
            if acao == "permissao":
                c.permissao = "editar" if request.form.get("permissao") == "editar" else "ver"
                flash(f"{c.nome} agora {'pode editar' if c.permissao == 'editar' else 'só pode ver'}.", "success")
            elif acao == "revogar":
                c.ativo = False
                flash(f"Acesso de {c.nome} revogado. O link parou de funcionar.", "success")
            elif acao == "reativar":
                c.ativo = True
                flash(f"Acesso de {c.nome} reativado.", "success")
            db.session.commit()
        return redirect(url_for("compartilhar_leads", pid=pid))
    comps = (pr.compartilhamentos.filter(or_(Compartilhamento.publico.is_(None), Compartilhamento.publico.is_(False)))
             .order_by(Compartilhamento.ativo.desc(), Compartilhamento.criado_em.desc()).all())
    links = {c.id: url_for("leads_compartilhado", token=c.token, _external=True) for c in comps}
    return render_template("compartilhar.html", pr=pr, comps=comps, links=links)


def compartilhamento_ou_404(token):
    c = Compartilhamento.query.filter_by(token=token, ativo=True).first()
    if not c:
        abort(404)
    return c


@app.route("/c/<token>")
def leads_compartilhado(token):
    c = compartilhamento_ou_404(token)
    c.ultimo_acesso = agora()
    db.session.commit()
    return render_leads(c.projeto, comp=c)


CAMPOS_LOTE = ("em_turma", "mtr")


def marcar_em_lote(pr):
    """Marca/desmarca EM TURMA ou MTR de várias linhas de Matrículas de uma vez
    (as selecionadas, ou todas as que batem com os filtros)."""
    fm = request.form
    campo, valor = fm.get("campo"), fm.get("valor") in ("1", "true", "on", "sim")
    if campo not in CAMPOS_LOTE:
        return {"ok": False, "erro": "Campo inválido."}, 400
    if fm.get("todos") == "1":
        f = {k: fm.get(f"f_{k}", "").strip() for k in
             ("ficha", "curso", "turma", "local", "obs", "mtr", "em_turma", "alocada", "bairro", "de", "ate", "q", "acesso")}
        _memoria_consultas()
        ids_q = q_unicos(base_leads(pr, f)).order_by(None).with_entities(Inscricao.id)
        try:      # "da linha X até a linha Y" (na ordem da tabela: Data Envio da primeira para a última)
            de_l = max(1, int(fm.get("de_linha") or 1))
            ate_l = int(fm.get("ate_linha")) if fm.get("ate_linha") else None
        except ValueError:
            return {"ok": False, "erro": "Linhas inválidas."}, 400
        if de_l > 1 or ate_l:
            if ate_l is not None and ate_l < de_l:
                return {"ok": False, "erro": "A linha final precisa ser maior que a inicial."}, 400
            ids_q = ordem_planilha(q_unicos(base_leads(pr, f))).with_entities(Inscricao.id).offset(de_l - 1)
            if ate_l:
                ids_q = ids_q.limit(ate_l - de_l + 1)
            ids_q = db.session.query(ids_q.subquery().c[0])
        alvo = Inscricao.query.filter(Inscricao.id.in_(ids_q.scalar_subquery()))
    else:
        try:
            ids = [int(x) for x in fm.get("ids", "").split(",") if x.strip()][:5000]
        except ValueError:
            return {"ok": False, "erro": "Seleção inválida."}, 400
        if not ids:
            return {"ok": False, "erro": "Nenhuma linha selecionada."}, 400
        alvo = Inscricao.query.filter(Inscricao.id.in_(ids))
    n = (alvo.filter(Inscricao.projeto_id == pr.id)
         .update({getattr(Inscricao, campo): valor, Inscricao.status_em: agora()}, synchronize_session=False))
    db.session.commit()
    invalidar_cache(pr.id)
    return {"ok": True, "alterados": n}


@app.route("/p/<int:pid>/leads/lote", methods=["POST"])
@login_required
def marcar_lote(pid):
    return marcar_em_lote(projeto_ou_404(pid))


@app.route("/c/<token>/leads/lote", methods=["POST"])
def marcar_lote_compartilhado(token):
    c = compartilhamento_ou_404(token)
    if c.permissao != "editar":
        abort(403)
    return marcar_em_lote(c.projeto)


@app.route("/c/<token>/leads/<int:iid>", methods=["POST"])
def atualizar_lead_compartilhado(token, iid):
    c = compartilhamento_ou_404(token)
    if c.permissao != "editar":
        abort(403)
    return salvar_lead(c.projeto, iid)


@app.route("/c/<token>/leads.csv")
def leads_compartilhado_csv(token):
    c = compartilhamento_ou_404(token)
    g.pode_ver_senha = c.permissao == "editar"
    return gerar_csv_leads(c.projeto)


@app.route("/p/<int:pid>/leads.csv")
@login_required
def exportar_leads_csv(pid):
    return gerar_csv_leads(projeto_ou_404(pid))


def gerar_csv_leads(pr):
    _memoria_consultas()
    """CSV de cada aba, com as mesmas colunas da planilha. Gerado aos poucos (streaming)."""
    aba = request.args.get("aba", "inscricoes")
    f = filtros_leads()
    garantir_unicos(pr)
    base = base_leads(pr, f)
    sim = lambda b_: "TRUE" if b_ else "FALSE"
    data_ = lambda i: i.criado_em.strftime("%d/%m/%Y %H:%M:%S") if i.criado_em else ""
    inscr = lambda i: [data_(i), i.protocolo, i.nome, i.genero, fmt_cpf(i.cpf), i.nascimento, fmt_tel(i.telefone),
                       i.email, i.cep, i.bairro, i.local, i.curso, i.turma, i.dias_aula, i.horario,
                       i.data_inicio, i.encerramento, i.endereco_curso, i.como_conheceu, i.endereco_aluno or ""]
    cab_inscr = ["Data Envio", "Protocolo", "Nome", "Gênero", "CPF", "Nascimento", "Whatsapp", "Email",
                 "CEP", "Bairro", "Local do Curso", "Curso", "Turma", "Dias de Aula", "Horário",
                 "Data de Início", "Encerramento", "Endereço do Curso", "Como Conheceu", "Endereço do Aluno"]
    sugestoes = None
    if aba == "matriculas":
        q = ordem_planilha(q_unicos(base))
        cab = ["OBS", "DATA", "NOME", "EM TURMA", "MTR", "CPF", "GÊNERO", "CURSO", "WHATSAPP", "CEP", "EMAIL",
               "LOCAL DO CURSO", "DATA DE INÍCIO", "HORÁRIO", "TURMA", "Dias De Aula", "NASCIMENTO"]
        linha = lambda i, _p: [i.obs or "", data_(i), i.nome, sim(i.em_turma), sim(i.mtr), fmt_cpf(i.cpf), i.genero,
                               i.curso, fmt_tel(i.telefone), i.cep, i.email, i.local, i.data_inicio, i.horario,
                               codigo_turma(i.turma), i.dias_aula, i.nascimento]
    elif aba == "portal":
        q = ordem_planilha(q_unicos(base).filter(Inscricao.mtr.is_(True)))
        cab = ["DATA", "ALUNO", "LOGIN", "SENHA", "CURSO", "TURMA", "LOCAL", "VISUALIZAÇÃO", "FREQUÊNCIA",
               "HORAS EAD", "1º CONTATO", "PIT 7", "PIT V"]
        mostra_senha = getattr(g, "pode_ver_senha", True)
        linha = lambda i, _p: [i.ava_em.strftime("%d/%m/%Y") if i.ava_em else "", i.nome, i.ava_login or "",
                               (i.ava_senha or "") if mostra_senha else ("••••" if i.ava_senha else ""), i.curso, i.turma or "", i.local,
                               sim(i.ava_visualizacao), i.ava_frequencia or "", i.ava_horas or "",
                               sim(i.ava_contato), sim(i.ava_pit7), sim(i.ava_pitv)]
    elif aba == "conferencias":
        q = q_erros_provaveis(base, pr.id).order_by(Inscricao.cpf, Inscricao.id)
        cab = cab_inscr + ["Motivo", "OBS sugerida"]
        sugestoes = True
        linha = lambda i, p_: inscr(i) + ["; ".join(t[1] for t in p_), next((t[2] for t in p_ if t[2]), "")]
    elif aba == "filtradas":
        q = ordem_planilha(q_unicos(base))
        cab, linha = cab_inscr, (lambda i, _p: inscr(i))
    else:
        q = query_leads(pr, f)
        cab, linha = cab_inscr, (lambda i, _p: inscr(i))

    def escrever(linhas_):
        buf = io.StringIO()
        csv.writer(buf, delimiter=";").writerows(linhas_)
        return buf.getvalue()

    def gerar():
        yield "﻿" + escrever([cab])
        lote = []
        for i in q.yield_per(1000):
            lote.append(i)
            if len(lote) >= 1000:
                pares = rotulos_conferencia(base, lote) if sugestoes else ((x, None) for x in lote)
                yield escrever(linha(x, p_) for x, p_ in pares)
                lote = []
        if lote:
            pares = rotulos_conferencia(base, lote) if sugestoes else ((x, None) for x in lote)
            yield escrever(linha(x, p_) for x, p_ in pares)

    nome = f"{slugify(pr.nome)}-{aba}-{datetime.now(TZ):%Y%m%d}.csv"
    return Response(stream_with_context(gerar()), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


# ══════════════════════════════════════════════════════════════════════════════
# ROTAS — LOGOS
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/logo/<int:fid>/<int:n>")
def logo(fid, n):
    ficha = db.session.get(Ficha, fid)
    if not ficha or n not in (1, 2):
        abort(404)
    dados = getattr(ficha, f"logo{n}")
    if not dados:
        abort(404)
    resp = Response(dados, mimetype=getattr(ficha, f"logo{n}_mime") or "image/png")
    resp.headers["Cache-Control"] = "public, max-age=300"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return resp


# ══════════════════════════════════════════════════════════════════════════════
# ROTAS — FICHA PÚBLICA (gerada automaticamente)
# ══════════════════════════════════════════════════════════════════════════════
PROGRESSO = {"inicio": 5, "dados": 35, "escolher": 65, "revisao": 90}


def _wkey(slug):
    return f"wiz:{slug}"


def render_ficha(ficha, etapa, form=None, erro=None):
    opcoes = montar_opcoes(ficha)
    if not ficha.inscricoes_abertas or not opcoes:
        etapa = "fechada"
    bens = linhas(ficha.beneficios)
    return render_template(
        "ficha.html", ficha=ficha, pal=montar_paleta(ficha.cor), etapa=etapa,
        progresso=PROGRESSO.get(etapa, 5), form=form or {}, erro=erro,
        opcoes=opcoes, grupos=agrupar_por_curso(opcoes, ficha.emojis), generos=GENEROS,
        como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
        badges=[(BADGE_EMOJIS[i % len(BADGE_EMOJIS)], b) for i, b in enumerate(bens[:3])],
        beneficios_texto=" • ".join(bens),
    )


@app.route("/f/<slug>")
def ficha_publica(slug):
    ficha = Ficha.query.filter_by(slug=slug).first_or_404()
    if ficha.pendente and not g.user:   # quem tem login vê a prévia para revisar
        abort(404)
    session.pop(_wkey(slug), None)
    return render_ficha(ficha, "inicio")


@app.route("/f/<slug>/inscricao", methods=["GET", "POST"])
def ficha_inscricao(slug):
    ficha = Ficha.query.filter_by(slug=slug).first_or_404()
    if request.method == "GET" or not ficha.inscricoes_abertas or ficha.pendente:
        return redirect(url_for("ficha_publica", slug=slug))

    chave = _wkey(slug)
    etapa = request.form.get("etapa", "inicio")
    fd = dict(session.get(chave, {}))

    # ── VOLTAR ──────────────────────────────────────────────
    if request.form.get("voltar"):
        anterior = {"dados": "inicio", "escolher": "dados", "revisao": "escolher"}.get(etapa, "inicio")
        return render_ficha(ficha, anterior, fd)

    # ── INÍCIO (turma escolhida no accordion) ───────────────
    if etapa == "inicio":
        op = opcao_por_id(ficha, request.form.get("opcao_id_inicio", "").strip())
        if op and not op["esgotada"]:
            preencher_turma(fd, op)
        session[chave] = fd
        return render_ficha(ficha, "dados", fd)

    # ── DADOS PESSOAIS ──────────────────────────────────────
    if etapa == "dados":
        for campo in ("nome", "cpf", "telefone", "nascimento", "email", "cep", "bairro", "genero"):
            fd[campo] = request.form.get(campo, "").strip()
        erros = validar_dados_pessoais(fd, ficha)
        fd["dados_ok"] = not erros
        session[chave] = fd
        if erros:
            return render_ficha(ficha, "dados", fd, " | ".join(erros))
        return render_ficha(ficha, "escolher", fd)

    # ── ESCOLHER TURMA ──────────────────────────────────────
    if etapa == "escolher":
        op = opcao_por_id(ficha, request.form.get("opcao_id", "").strip())
        if not op:
            return render_ficha(ficha, "escolher", fd, "Selecione uma turma.")
        if op["esgotada"]:
            return render_ficha(ficha, "escolher", fd, "Essa turma está com as vagas esgotadas. Escolha outra.")
        preencher_turma(fd, op)
        session[chave] = fd
        return render_ficha(ficha, "revisao", fd)

    # ── REVISÃO / CONFIRMAR ─────────────────────────────────
    if etapa == "revisao":
        fd["como_conheceu"] = request.form.get("como_conheceu_tmp", "").strip()
        if fd["como_conheceu"] not in COMO_CONHECEU_OPCOES:
            fd["como_conheceu"] = ""
        session[chave] = fd
        erros = validar_dados_pessoais(fd, ficha)
        if erros:
            return render_ficha(ficha, "dados", fd, " | ".join(erros))
        op = opcao_por_id(ficha, fd.get("opcao_id"))
        if not op:
            return render_ficha(ficha, "escolher", fd, "Essa turma não está mais disponível. Escolha outra.")
        if op["esgotada"]:
            return render_ficha(ficha, "escolher", fd, "As vagas dessa turma acabaram de esgotar. Escolha outra.")
        preencher_turma(fd, op)
        if request.form.get("confirma_termos_tmp") != "sim":
            return render_ficha(ficha, "revisao", fd, "Marque a caixa de confirmação para finalizar.")

        cpf = re.sub(r"\D", "", fd.get("cpf", ""))
        # mantido: a mesma pessoa não se inscreve 2x na MESMA turma (outros repetidos entram e são limpos nas Filtradas)
        if Inscricao.query.filter_by(ficha_id=ficha.id, turma_uid=op["id"], cpf=cpf).first():
            return render_ficha(ficha, "revisao", fd, "Este CPF já está inscrito nesta turma.")

        momento = datetime.now(TZ)
        protocolo = momento.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6].upper()
        insc = Inscricao(
            ficha_id=ficha.id, turma_uid=op["id"], protocolo=protocolo,
            nome=fd["nome"], genero=fd["genero"], cpf=cpf, nascimento=fd["nascimento"],
            telefone=re.sub(r"\D", "", fd["telefone"]), email=fd["email"], cep=fd["cep"],
            bairro=fd["bairro"], curso=op["curso"], local=op["local"], turma=op["turma"],
            dias_aula=op["dias_aula"], horario=op["horario"], data_inicio=op["data_inicio"],
            encerramento=op["encerramento"], endereco_curso=op["endereco_curso"],
            como_conheceu=fd["como_conheceu"], criado_em=momento.replace(tzinfo=None),
            projeto_id=ficha.projeto_id, unico=False if ficha.projeto_id else None,
        )
        db.session.add(insc)
        db.session.commit()
        recalcular_grupo(ficha.projeto_id, cpf, op["curso"])
        if ficha.planilha_id:
            agendar_envio_planilha(insc.id)

        session.pop(chave, None)
        session[f"conf:{slug}"] = {
            "protocolo": protocolo, "nome": insc.nome, "curso": insc.curso,
            "local": insc.local, "turma": insc.turma, "dias_aula": insc.dias_aula,
            "horario": insc.horario, "data_inicio": insc.data_inicio,
            "encerramento": insc.encerramento, "endereco_curso": insc.endereco_curso,
        }
        return redirect(url_for("ficha_confirmacao", slug=slug))

    return redirect(url_for("ficha_publica", slug=slug))


@app.route("/f/<slug>/confirmacao")
def ficha_confirmacao(slug):
    ficha = Ficha.query.filter_by(slug=slug).first_or_404()
    conf = session.get(f"conf:{slug}")
    if not conf:
        return redirect(url_for("ficha_publica", slug=slug))
    link = link_ficha(ficha)
    msg = f"Acabei de me inscrever em uma oportunidade de qualificação profissional. Confira aqui: {link}"
    return render_template("ficha_confirmacao.html", ficha=ficha, pal=montar_paleta(ficha.cor),
                           conf=conf, whatsapp_url=f"https://wa.me/?text={quote(msg)}",
                           passos=linhas(ficha.proximos_passos))


# ══════════════════════════════════════════════════════════════════════════════
# ERROS
# ══════════════════════════════════════════════════════════════════════════════
@app.errorhandler(400)
def erro_400(_e):
    return render_template("erro.html", titulo="Sessão expirada",
                           mensagem="Recarregue a página e tente novamente."), 400


@app.errorhandler(403)
def erro_403(_e):
    return render_template("erro.html", titulo="Sem permissão",
                           mensagem="Este link é só para visualizar."), 403


@app.errorhandler(404)
def erro_404(_e):
    return render_template("erro.html", titulo="Página não encontrada",
                           mensagem="Confira se o link está correto."), 404


@app.errorhandler(413)
def erro_413(_e):
    return render_template("erro.html", titulo="Arquivo grande demais",
                           mensagem=f"Os logos devem ter no máximo {MAX_LOGO_MB}MB cada e as planilhas "
                                    "importadas até 40MB. Volte e escolha um arquivo menor (ou divida a planilha)."), 413


# ══════════════════════════════════════════════════════════════════════════════
# BACKUP NA PLANILHA — a cada 5 min, as INSCRIÇÕES-FILTRADAS do projeto vão para a aba "INSCRICOES"
# ══════════════════════════════════════════════════════════════════════════════
ABA_BACKUP = "INSCRICOES"
INTERVALO_BACKUP = timedelta(minutes=5)
CAB_BACKUP = ["Data Envio", "Protocolo", "Nome", "Gênero", "CPF", "Nascimento", "Whatsapp", "Email",
              "CEP", "Bairro", "Local do Curso", "Curso", "Turma", "Dias de Aula", "Horário",
              "Data de Início", "Encerramento", "Endereço do Curso", "Como Conheceu", "Endereço do Aluno",
              "OBS", "EM TURMA", "MTR"]
LIMITE_CELULAS_SHEETS = 9_500_000


def _q_backup(pr):
    return ordem_planilha(q_unicos(Inscricao.query.filter(Inscricao.projeto_id == pr.id)))


def _linha_backup(i):
    return [i.criado_em.strftime("%d/%m/%Y %H:%M:%S") if i.criado_em else "", i.protocolo or "", i.nome or "",
            i.genero or "", fmt_cpf(i.cpf), i.nascimento or "", fmt_tel(i.telefone), i.email or "", i.cep or "",
            i.bairro or "", i.local or "", i.curso or "", i.turma or "", i.dias_aula or "", i.horario or "",
            i.data_inicio or "", i.encerramento or "", i.endereco_curso or "", i.como_conheceu or "",
            i.endereco_aluno or "", i.obs or "", bool(i.em_turma), bool(i.mtr)]


def enviar_backup(pr):
    """Escreve tudo na aba INSCRICOES (cria se não existir), em partes de 5.000 linhas
    (não carrega tudo na memória). Devolve o nº de linhas enviadas."""
    total = _q_backup(pr).order_by(None).count()
    ncol, nlin = len(CAB_BACKUP), max(total + 1, 2)
    if nlin * ncol > LIMITE_CELULAS_SHEETS:
        raise RuntimeError(f"{total:,} leads passam do limite de células do Google Sheets".replace(",", "."))
    sh = _cliente_sheets().open_by_key(pr.backup_planilha_id)
    try:
        ws = sh.worksheet(ABA_BACKUP)
    except Exception as exc:
        if "WorksheetNotFound" not in type(exc).__name__:
            raise
        ws = sh.add_worksheet(title=ABA_BACKUP, rows=nlin, cols=ncol)
    ws.resize(rows=nlin, cols=ncol)            # tira as linhas que sobraram do envio anterior
    lote, inicio = [CAB_BACKUP], 1
    for i in _q_backup(pr).yield_per(2000):
        lote.append(_linha_backup(i))
        if len(lote) >= 5000:
            ws.update(lote, f"A{inicio}", value_input_option="RAW")
            inicio += len(lote)
            lote = []
    if lote:
        ws.update(lote, f"A{inicio}", value_input_option="RAW")
    col_turma = CAB_BACKUP.index("EM TURMA")
    sh.batch_update({"requests": [
        {"setDataValidation": {"range": {"sheetId": ws.id, "startRowIndex": 1, "endRowIndex": nlin,
                                         "startColumnIndex": col_turma, "endColumnIndex": col_turma + 2},
                               "rule": {"condition": {"type": "BOOLEAN"}}}},     # caixinhas, como na aba Matrículas
        {"updateSheetProperties": {"properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        {"repeatCell": {"range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat.textFormat.bold"}},
    ]})
    return total


def _reservar_backup(pid, forcar=False):
    """Só um processo (worker) envia cada projeto por vez."""
    limite = agora() - timedelta(minutes=4)
    q = Projeto.query.filter(Projeto.id == pid, or_(Projeto.backup_reservado_em.is_(None),
                                                     Projeto.backup_reservado_em < limite))
    if not forcar:
        q = q.filter(or_(Projeto.backup_em.is_(None), Projeto.backup_em < agora() - INTERVALO_BACKUP + timedelta(seconds=20)))
    n = q.update({Projeto.backup_reservado_em: agora()}, synchronize_session=False)
    db.session.commit()
    return n == 1


def rodar_backup(pid, forcar=False):
    if not _reservar_backup(pid, forcar):
        return None
    pr = db.session.get(Projeto, pid)
    try:
        n = enviar_backup(pr)
        pr.backup_em, pr.backup_linhas, pr.backup_erro = agora(), n, None
        resultado = None
    except Exception as exc:
        db.session.rollback()
        pr = db.session.get(Projeto, pid)
        nome = type(exc).__name__
        if "PermissionError" in nome or "403" in str(exc):
            msg = f"sem permissão — compartilhe a planilha com {email_conta_servico()} como Editor"
        elif "SpreadsheetNotFound" in nome or "404" in str(exc):
            msg = "planilha não encontrada — confira o link"
        elif not _credenciais_google():
            msg = "a conta do Google para planilhas ainda não foi configurada no servidor"
        else:
            msg = str(exc)[:300] or nome
        pr.backup_erro = msg
        resultado = msg
        print(f"[Fichly] backup do projeto {pid}: {msg}", flush=True)
    pr.backup_reservado_em = None
    db.session.commit()
    return resultado


def _laco_backup():
    """Fica rodando em segundo plano: a cada minuto vê quais projetos já passaram dos 5 minutos."""
    time.sleep(20)
    while True:
        try:
            with app.app_context():
                ids = [p for (p,) in db.session.query(Projeto.id).filter(
                    Projeto.backup_ativo.is_(True), Projeto.backup_planilha_id.isnot(None)).all()]
                for pid in ids:
                    rodar_backup(pid)
                db.session.remove()
        except Exception as exc:
            print(f"[Fichly] backup: {exc}", flush=True)
        time.sleep(60)


if not os.environ.get("FICHLY_SEM_BACKUP"):
    threading.Thread(target=_laco_backup, daemon=True, name="backup-planilha").start()


@app.route("/p/<int:pid>/backup", methods=["GET", "POST"])
@login_required
def backup_planilha(pid):
    pr = projeto_ou_404(pid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "salvar":
            pid_planilha = extrair_id_planilha(request.form.get("planilha", ""))
            if not pid_planilha:
                flash("Cole o link da planilha do Google (docs.google.com/spreadsheets/d/...).", "error")
                return redirect(url_for("backup_planilha", pid=pr.id))
            pr.backup_planilha_id, pr.backup_ativo, pr.backup_erro, pr.backup_em = pid_planilha, True, None, None
            db.session.commit()
            erro = rodar_backup(pr.id, forcar=True)
            flash(f"Não foi possível enviar: {erro}." if erro else
                  "Planilha ligada! Os dados já foram enviados e serão atualizados a cada 5 minutos.",
                  "error" if erro else "success")
        elif acao == "agora" and pr.backup_planilha_id:
            erro = rodar_backup(pr.id, forcar=True)
            flash(f"Não foi possível enviar: {erro}." if erro else "Planilha atualizada agora.", "error" if erro else "success")
        elif acao == "desativar":
            pr.backup_ativo = False
            db.session.commit()
            flash("Backup desligado. A planilha fica como está e não recebe mais atualizações.", "success")
        elif acao == "ativar" and pr.backup_planilha_id:
            pr.backup_ativo = True
            db.session.commit()
            rodar_backup(pr.id, forcar=True)
            flash("Backup ligado de novo.", "success")
        return redirect(url_for("backup_planilha", pid=pr.id))
    return render_template("backup.html", pr=pr, email_servico=email_conta_servico(), aba=ABA_BACKUP,
                           link=link_aba(pr.backup_planilha_id, None) if pr.backup_planilha_id else None)


def _iniciar_migracao_maiusculas():
    def tarefa():
        with app.app_context():
            migrar_maiusculas()
    EXECUTOR_RECALCULO.submit(tarefa)


_iniciar_migracao_maiusculas()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1")

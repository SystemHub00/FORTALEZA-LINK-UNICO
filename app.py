import os
import re
import traceback
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote
import requests
from flask import Flask, redirect, render_template_string, request, session, url_for
from gsheet_utils import append_to_sheet
ALLOWED_EMAIL_PATTERN = re.compile(
    r"^[a-zA-Z0-9_.+-]+@((gmail|hotmail|outlook|yahoo)\.(com|com\.br))$",
    re.IGNORECASE,
)
NAME_PATTERN = re.compile(r"[A-Za-zÀ-ÿ '´`^~.-]+")
VALID_DDDS = {
    "11","12","13","14","15","16","17","18","19",
    "21","22","24","27","28",
    "31","32","33","34","35","37","38",
    "41","42","43","44","45","46","47","48","49",
    "51","53","54","55",
    "61","62","63","64","65","66","67","68","69",
    "71","73","74","75","77","79",
    "81","82","83","84","85","86","87","88","89",
    "91","92","93","94","95","96","97","98","99",
}
LOCAL_OPTIONS = [
    {"id": "5",  "nome": "CONSELHO COMUNITÁRIO DO PARQUE SÃO JOSÉ"},
    {"id": "6",  "nome": "INSTITUTO LOURDES VIANA"},
    {"id": "7",  "nome": "INSTITUTO NOVO RENASCER"},
    {"id": "11", "nome": "REGIONAL V - PROJETO AMIGOS DE DEUS (Projeto Tia Katia)"},
    {"id": "14", "nome": "REGIONAL II - INSTITUTO ESCOLHI AMAR"},
    {"id": "15", "nome": "REGIONAL I - INSTITUTO VIVA AGAPÊ"},
    {"id": "16", "nome": "IEQ JARDIM GUANABARA"},
    {"id": "17", "nome": "REGIONAL II - INSTITUTO LOURDES VIANA"},
    {"id": "18", "nome": "REGIONAL IV - INSTITUTO VIVA IDOSO"},
    {"id": "19", "nome": "REGIONAL V - PROJETO AMIGOS DE DEUS (Colégio Pequeno Aprendiz)"},
    {"id": "20", "nome": "REGIONAL V - CRECHE NOVO MUNDO PIONEIRO"},
    {"id": "22", "nome": "REGIONAL V - ESPAÇO DO PROJETO VIDA EM MOVIMENTO"},
    {"id": "23", "nome": "REGIONAL IX - CUCA JANGURUSSU"},
    {"id": "24", "nome": "REGIONAL VIII - CUCA JOSÉ WALTER"},
    {"id": "25", "nome": "REGIONAL V - SECRETARIA EXECUTIVA"},
    {"id": "26", "nome": "REGIONAL XI - CUCA PICI"},
    {"id": "27", "nome": "REGIONAL VIII - CAOF (CENTRO DE APOIO E ORIENTAÇÃO)"},
    {"id": "28", "nome": "CRE BOM JARDIM (CENTRO DE REFERÊNCIA DO EMPREENDEDOR)"},
    {"id": "29", "nome": "SINE MUNICIPAL PARQUELÂNDIA"},
    {"id": "30", "nome": "SINE MUNICIPAL ALDEOTA"},
    {"id": "31", "nome": "SINE MUNICIPAL SIQUEIRA"},
    {"id": "32", "nome": "SINE MUNICIPAL MARAPONGA"},
    {"id": "33", "nome": "SINE MUNICIPAL PANAMERICANO"},
    {"id": "34", "nome": "ATELIÊ CONJUNTO CEARÁ"},
    {"id": "35", "nome": "ATELIÊ CONJUNTO PALMEIRAS"},
    {"id": "36", "nome": "ATELIÊ BARRA DO CEARÁ"},
    {"id": "37", "nome": "ATELIÊ CANIDEZINHO (CENTRO CULTURAL)"},
    {"id": "38", "nome": "CRAS DA SERRINHA"},
    {"id": "39", "nome": "CENTRO DE REFERÊNCIA DO EMPREENDEDOR (CRE) DE MESSEJANA"},
]
COURSE_CATALOG = [
    {"id": "1",  "nome": "INTELIGÊNCIA ARTIFICIAL"},
    {"id": "2",  "nome": "MARKETING DIGITAL"},
    {"id": "3",  "nome": "OFICINA DE DANÇA"},
    {"id": "4",  "nome": "DESIGNER DE UNHAS"},
    {"id": "5",  "nome": "RECEPCIONISTA"},
    {"id": "6",  "nome": "MANICURE"},
    {"id": "7",  "nome": "EXTENSÃO DE CÍLIOS"},
    {"id": "8",  "nome": "SOCIAL MEDIA"},
    {"id": "9",  "nome": "TRANCISTA"},
    {"id": "10", "nome": "AUXILIAR ADMINISTRATIVO"},
    {"id": "11", "nome": "DESIGNER DE SOBRANCELHAS"},
    {"id": "12", "nome": "COSTURA"},
    {"id": "13", "nome": "ASSISTENTE DE LOGÍSTICA"},
    {"id": "14", "nome": "MONITOR LAZER E RECREAÇÃO"},
    {"id": "15", "nome": "PEDICURE"},
]
ADDRESS_OPTIONS = {
    "5":  "📍Rua Costa Freire, nº 2238, bairro Parangaba - Fortaleza, CE - CEP.: 60.730-255",
    "6":  "📍Rua Júlia Vasconcelos, nº 199 - Tatuapé - Fortaleza, CE - CEP.: 60125-150",
    "7":  "📍Travessa Ferreira dos Santos, nº 8b, bairro Álvaro Weyne - Fortaleza, CE - CEP.: 60.335-570",
    "11": "📍Rua Humberto Lomeu, nº 2074 - bairro Granja Portugal - Fortaleza, CE - CEP.: 60540-355",
    "14": "📍Rua Rosário, nº 38 - Bairro Aldeota. Fortaleza, CE - CEP.: 60.135-310",
    "15": "📍Rua Pedro Sampaio, nº 453 - bairro Vila Velha - Fortaleza, CE - CEP.: 60346-285",
    "16": "📍Rua Cariús, nº 669, bairro Jardim Guanabara - Fortaleza, CE - CEP.: 60.346-270",
    "18": "📍Rua Nove, nº 803, bairro Passaré - Fortaleza, CE - CEP.: 60.810-670",
    "19": "📍Rua Londrina, nº 1972 - bairro Granja Portugal - Fortaleza, CE - CEP.: 60540-485",
    "20": "📍Rua Pereira Barbosa, nº 1460 - bairro Siqueira - Fortaleza, CE - CEP.: 60732-382",
    "22": "📍Rua Barra Mansa, nº 478, bairro Bom Jardim - Fortaleza, CE - CEP.: 60.540-060",
    "23": "📍Avenida Governador Leonel Brizola, S/N, bairro Jangurussu - Fortaleza, CE - CEP.: 60.866-681",
    "24": "📍Rua 69, S/N, bairro Prefeito José Walter - Fortaleza, CE - CEP.: 60.810-670",
    "25": "📍Avenida Oscar Araripe, nº 1030, bairro Bom Jardim - Fortaleza, CE - CEP.: 60.543-452",
    "26": "📍Rua Coronel Matos Dourados, nº 1499, bairro Planalto Pici - Fortaleza, CE - CEP.: 60.360-561",
    "27": "📍Rua H, nº 61, bairro Parque Dois Irmãos - Fortaleza, CE - CEP.: 60810-670",
    "28": "📍Avenida Oscar Araripe, nº 1030, bairro Bom Jardim - Fortaleza, CE - CEP.: 60543-452",
    "29": "📍Rua Dom Lino, nº 546, bairro Parquelândia - Fortaleza, CE - CEP.: 60.450-285",
    "30": "📍Avenida Santos Dumont, nº 2500, bairro Aldeota - Fortaleza, CE - CEP.: 60.150-161",
    "31": "📍Avenida Augusto dos Anjos, nº 2466, bairro Bonsucesso (prédio da antiga Regional) - Fortaleza, CE - CEP.: 60542-164",
    "32": "📍Rua Francisco Glicério, nº 290, bairro Maraponga - Fortaleza, CE - CEP.: 60040-531",
    "33": "📍Rua Rio Grande do Sul, nº 860, bairro Panamericano - Fortaleza, CE - CEP.: 60440-131",
    "34": "📍Avenida Alanis Maria Laurindo de Oliveira, nº 461, bairro Conjunto Ceará - Fortaleza, CE - CEP.: 60533-603",
    "35": "📍Avenida Castelo de Castro, nº 2842, bairro Conjunto Palmeiras - Fortaleza, CE - CEP.: 60870-066",
    "36": "📍Avenida Presidente Castelo Branco, nº 6417, bairro Barra do Ceará - Fortaleza, CE - CEP.: 60334-105",
    "37": "📍Avenida General Osório de Paiva, nº 6061, bairro Canindezinho - Fortaleza, CE - CEP.: 60731-335",
    "38": "📍Rua Inácio Parente, nº 100, bairro Serrinha - Fortaleza, CE - CEP.: 60741-280",
    "39": "📍Rua Dr. Pergentino Maia, nº 379, bairro Messejana - Fortaleza, CE - CEP.: 60840-045",
}
# Turmas finalizadas removidas em 06/10/2026:
# 26/INAT-004, 26/MARK-006, 26/RECP-001, 26/SOMD-008, 26/MNCR-010
# Turmas removidas em 08/10/2026 (local REGIONAL V - CRECHE NOVO MUNDO PIONEIRO):
# 26/INAT-007 - Inteligência Artificial, 26/MARK-008 - Marketing Digital
# Turma removida em 15/10/2026:
# 26/TRNC-005 - Trancista (REGIONAL V - ESPAÇO DO PROJETO VIDA EM MOVIMENTO)
# Turmas encerradas removidas em 26/10/2026:
# 26/SOMD-009 - Social Media (REGIONAL II - INSTITUTO ESCOLHI AMAR) — enc. 21/10/2026
# 26/MARK-007 - Marketing Digital (REGIONAL I - INSTITUTO VIVA AGAPÊ) — enc. 08/10/2026
# 26/SOMD-010 - Social Media (REGIONAL IV - INSTITUTO VIVA IDOSO) — enc. 15/10/2026
# 26/INAT-005 - Inteligência Artificial (REGIONAL V - PROJETO AMIGOS DE DEUS - Colégio Pequeno Aprendiz) — enc. 08/10/2026
# 26/INAT-006 - Inteligência Artificial (REGIONAL V - PROJETO AMIGOS DE DEUS - Colégio Pequeno Aprendiz) — enc. 08/10/2026
# 26/ADMN-005 - Auxiliar Administrativo (REGIONAL V - CRECHE NOVO MUNDO PIONEIRO) — enc. 14/10/2026
# 26/COST-001 - Costura (REGIONAL IX - CUCA JANGURUSSU) — enc. 23/10/2026
# 26/COST-002 - Costura (REGIONAL VIII - CUCA JOSÉ WALTER) — enc. 23/10/2026
# 26/COST-003 - Costura (REGIONAL V - SECRETARIA EXECUTIVA) — enc. 23/10/2026
# 26/COST-004 - Costura (REGIONAL XI - CUCA PICI) — enc. 23/10/2026
# Turmas removidas em 28/10/2026:
# 26/ADMN-004 - Auxiliar Administrativo (REGIONAL II - INSTITUTO LOURDES VIANA) — enc. 05/11/2026
# 26/MARK-010 - Marketing Digital (IEQ JARDIM GUANABARA) — enc. 04/11/2026
# Turma removida em 30/10/2026:
# 26/MNCR-011 - Manicure (CRE BOM JARDIM) — enc. 11/11/2026
# Turma removida em 03/11/2026:
# 26/DSUN-007 - Designer de Unhas (REGIONAL VIII - CAOF) — enc. 13/11/2026
# Turmas removidas em 05/11/2026:
# 26/ADMN-007 - Auxiliar Administrativo (SINE MUNICIPAL PARQUELÂNDIA) — início 17/11/2026, encerramento 01/12/2026
# 26/MNCR-012 - Manicure (SINE MUNICIPAL PARQUELÂNDIA) — início 16/11/2026, encerramento 20/11/2026
# 26/ASLO-01 - Assistente de Logística (SINE MUNICIPAL ALDEOTA) — início 17/11/2026, encerramento 01/12/2026
# 26/RECP-003 - Recepcionista (SINE MUNICIPAL SIQUEIRA) — início 17/11/2026, encerramento 01/12/2026
# 26/MLRE-01 - Monitor Lazer e Recreação (SINE MUNICIPAL SIQUEIRA) — início 17/11/2026, encerramento 01/12/2026
# Turma removida em 05/11/2026:
# 26/TRNC-006 - Trancista (CRE BOM JARDIM) — início 16/11/2026, encerramento 20/11/2026
# Turma removida em 06/11/2026:
# 26/DSBR-013 - Designer de Sobrancelhas (REGIONAL VIII - CAOF) — início 09/11/2026, encerramento 13/11/2026
# Turmas atualizadas em 13/11/2026:
# 26/COST-005 - Costura (REGIONAL VIII - CUCA JOSÉ WALTER) — início 17/11/2026, encerramento 04/12/2026
# 26/COST-006 - Costura (REGIONAL V - SECRETARIA EXECUTIVA) — início 17/11/2026, encerramento 04/12/2026
# 26/COST-007 - Costura (REGIONAL XI - CUCA PICI) — início 17/11/2026, encerramento 04/12/2026
# Turmas removidas em 13/11/2026 (encerradas):
# 26/COST-005 - Costura (REGIONAL VIII - CUCA JOSÉ WALTER)
# 26/COST-006 - Costura (REGIONAL V - SECRETARIA EXECUTIVA)
# 26/COST-007 - Costura (REGIONAL XI - CUCA PICI)
# Turmas removidas em 19/11/2026:
# 26/ADMN-007 - Auxiliar Administrativo (SINE MUNICIPAL PARQUELÂNDIA) — início 17/11/2026, encerramento 01/12/2026
# 26/MNCR-012 - Manicure (SINE MUNICIPAL PARQUELÂNDIA) — início 16/11/2026, encerramento 20/11/2026
# 26/ASLO-001 - Assistente de Logística (SINE MUNICIPAL ALDEOTA) — início 17/11/2026, encerramento 01/12/2026
# 26/MLRE-001 - Monitor Lazer e Recreação (SINE MUNICIPAL SIQUEIRA) — início 17/11/2026, encerramento 01/12/2026
# Turma atualizada em 19/11/2026:
# 26/DSBR-014 - Designer de Sobrancelhas (SINE MUNICIPAL PARQUELÂNDIA) — dias de aula: "Terça e Quinta" -> "Segunda a Sexta"
# Turmas removidas em 23/11/2026:
# 26/COST-008 - Costura (ATELIÊ CONJUNTO CEARÁ) — horário 08h até 12h
# 26/COST-009 - Costura (ATELIÊ CONJUNTO PALMEIRAS) — horário 08h até 12h
# 26/COST-010 - Costura (ATELIÊ BARRA DO CEARÁ) — horário 08h até 12h
# 26/COST-012 - Costura (ATELIÊ BARRA DO CEARÁ) — horário 13h até 17h
# 26/EXTC-007 - Extensão de Cílios (SINE MUNICIPAL ALDEOTA)
# 26/INAT-009 - Inteligência Artificial (SINE MUNICIPAL MARAPONGA)
# Turmas adicionadas em 16/11/2026:
# Turmas adicionadas em 23/11/2026:
# 26/MNCR-013 - Manicure (CENTRO DE REFERÊNCIA DO EMPREENDEDOR (CRE) DE MESSEJANA)
TURMA_OPTIONS = [
    # OPÇÃO 1 — PEDICURE
    {"id": "1", "curso_id": "15", "local_id": "28", "turma_codigo": "26/PEDI-004",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 20,
     "data_inicio": "30/11/2026", "encerramento": "04/12/2026", "endereco_id": "28"},
    # OPÇÃO 2 — DESIGNER DE SOBRANCELHAS (dias alterados em 19/11/2026)
    {"id": "2", "curso_id": "11", "local_id": "29", "turma_codigo": "26/DSBR-014",
     "dias_aula": "Segunda a Sexta", "horario": "13h30 até 16h30", "vagas": 30,
     "data_inicio": "30/11/2026", "encerramento": "04/12/2026", "endereco_id": "29"},
    # OPÇÃO 5 — MARKETING DIGITAL
    {"id": "5", "curso_id": "2", "local_id": "33", "turma_codigo": "26/MARK-011",
     "dias_aula": "Terça e Quinta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "01/12/2026", "encerramento": "15/12/2026", "endereco_id": "33"},
    # OPÇÃO 6 — ASSISTENTE DE LOGÍSTICA
    {"id": "6", "curso_id": "13", "local_id": "33", "turma_codigo": "26/ASLO-002",
     "dias_aula": "Terça e Quinta", "horario": "09h até 12h", "vagas": 30,
     "data_inicio": "01/12/2026", "encerramento": "15/12/2026", "endereco_id": "33"},
    # OPÇÃO 7 — SOCIAL MEDIA
    {"id": "7", "curso_id": "8", "local_id": "32", "turma_codigo": "26/SOMD-011",
     "dias_aula": "Terça e Quinta", "horario": "09h até 12h", "vagas": 30,
     "data_inicio": "01/12/2026", "encerramento": "15/12/2026", "endereco_id": "32"},
    # OPÇÃO 8 — DESIGNER DE UNHAS
    {"id": "8", "curso_id": "4", "local_id": "28", "turma_codigo": "26/DSUN-008",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "07/12/2026", "encerramento": "11/12/2026", "endereco_id": "28"},
    # OPÇÃO 9 — DESIGNER DE SOBRANCELHAS
    {"id": "9", "curso_id": "11", "local_id": "28", "turma_codigo": "26/DSBR-015",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "14/12/2026", "encerramento": "18/12/2026", "endereco_id": "28"},
    # ── Turmas adicionadas em 19/11/2026 ──
    # OPÇÃO 17 — COSTURA
    {"id": "17", "curso_id": "12", "local_id": "37", "turma_codigo": "26/COST-011",
     "dias_aula": "Terça a Sexta", "horario": "08h até 12h", "vagas": 30,
     "data_inicio": "01/12/2026", "encerramento": "18/12/2026", "endereco_id": "37"},
    # OPÇÃO 19 — COSTURA
    {"id": "19", "curso_id": "12", "local_id": "35", "turma_codigo": "26/COST-013",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "03/12/2026", "encerramento": "18/12/2026", "endereco_id": "35"},
    # OPÇÃO 20 — COSTURA
    {"id": "20", "curso_id": "12", "local_id": "38", "turma_codigo": "26/COST-014",
     "dias_aula": "Segunda a Sexta", "horario": "08h até 12h", "vagas": 30,
     "data_inicio": "03/12/2026", "encerramento": "18/12/2026", "endereco_id": "38"},
    # OPÇÃO 21 — COSTURA
    {"id": "21", "curso_id": "12", "local_id": "34", "turma_codigo": "26/COST-015",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "03/12/2026", "encerramento": "18/12/2026", "endereco_id": "34"},
    # OPÇÃO 22 — COSTURA
    {"id": "22", "curso_id": "12", "local_id": "38", "turma_codigo": "26/COST-016",
     "dias_aula": "Segunda a Sexta", "horario": "13h até 17h", "vagas": 30,
     "data_inicio": "03/12/2026", "encerramento": "18/12/2026", "endereco_id": "38"},
    # ── Turmas adicionadas em 23/11/2026 ──
    # OPÇÃO 23 — MANICURE
    {"id": "23", "curso_id": "6", "local_id": "39", "turma_codigo": "26/MNCR-013",
     "dias_aula": "Segunda a Sexta", "horario": "08h até 12h", "vagas": 30,
     "data_inicio": "07/12/2026", "encerramento": "11/12/2026", "endereco_id": "39"},
]
COMO_CONHECEU_OPCOES = ["Facebook", "Instagram", "Whatsapp", "Outros"]
def build_course_options():
    local_by_id  = {opt["id"]: opt for opt in LOCAL_OPTIONS}
    course_by_id = {opt["id"]: opt for opt in COURSE_CATALOG}
    options = []
    for t in TURMA_OPTIONS:
        local  = local_by_id[t["local_id"]]
        course = course_by_id[t["curso_id"]]
        options.append({
            "id":             t["id"],
            "curso_id":       t["curso_id"],
            "local_id":       t["local_id"],
            "local":          local["nome"],
            "curso":          course["nome"],
            "turma":          f"{t['turma_codigo']} - {course['nome']}",
            "dias_aula":      t["dias_aula"],
            "horario":        t["horario"],
            "data_inicio":    t["data_inicio"],
            "encerramento":   t["encerramento"],
            "endereco_curso": ADDRESS_OPTIONS[t["endereco_id"]],
        })
    return options
COURSE_OPTIONS       = build_course_options()
COURSE_OPTIONS_BY_ID = {opt["id"]: opt for opt in COURSE_OPTIONS}
COURSE_CATALOG_BY_ID = {opt["id"]: opt for opt in COURSE_CATALOG}
LOCAL_OPTIONS_BY_ID  = {opt["id"]: opt for opt in LOCAL_OPTIONS}
_LOCAIS_COM_TURMA    = {t["local_id"] for t in TURMA_OPTIONS}
ACTIVE_LOCAL_OPTIONS = [opt for opt in LOCAL_OPTIONS if opt["id"] in _LOCAIS_COM_TURMA]
_CURSOS_ATIVOS_IDS   = {t["curso_id"] for t in TURMA_OPTIONS}
ACTIVE_COURSE_CATALOG = [c for c in COURSE_CATALOG if c["id"] in _CURSOS_ATIVOS_IDS]
COURSE_INFO          = COURSE_OPTIONS[0] if COURSE_OPTIONS else None
def build_whatsapp_share_url(home_url):
    message = ("Acabei de me inscrever em uma oportunidade de qualificacao profissional. Confira aqui: " + home_url)
    return f"https://wa.me/?text={quote(message)}"
def get_course_option(option_id):
    return COURSE_OPTIONS_BY_ID.get(str(option_id or ""))
def fill_form_data_from_option(form_data, option):
    form_data["local_id"]       = option["local_id"]
    form_data["curso_id"]       = option["curso_id"]
    form_data["opcao_id"]       = option["id"]
    form_data["local"]          = option["local"]
    form_data["curso"]          = option["curso"]
    form_data["turma"]          = option["turma"]
    form_data["dias_aula"]      = option["dias_aula"]
    form_data["horario"]        = option["horario"]
    form_data["data_inicio"]    = option["data_inicio"]
    form_data["encerramento"]   = option["encerramento"]
    form_data["endereco_curso"] = option["endereco_curso"]
def fill_form_data_from_selection(form_data):
    opcao_id = form_data.get("opcao_id")
    local_id = form_data.get("local_id")
    curso_id = form_data.get("curso_id")
    if opcao_id:
        matched = COURSE_OPTIONS_BY_ID.get(str(opcao_id))
        if matched:
            fill_form_data_from_option(form_data, matched)
            return
    if local_id and curso_id:
        matched = next((o for o in COURSE_OPTIONS if o["local_id"]==str(local_id) and o["curso_id"]==str(curso_id)), None)
        if matched:
            fill_form_data_from_option(form_data, matched)
            return
    for key in ("local","curso","turma","dias_aula","horario","data_inicio","encerramento","endereco_curso","opcao_id"):
        form_data.setdefault(key, "")

BACKGROUND_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="inscricao")
app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "fortaleza-chave-secreta-padrao")
SUPABASE_URL     = "https://egpyhfzatabyftwajoad.supabase.co/functions/v1/fgm-fortaleza-register"
SUPABASE_API_KEY = os.environ.get("SUPABASE_API_KEY") or os.environ.get("FGM_FORTALEZA_API_KEY", "")

def _com_tentativas(nome, funcao, tentativas=3, espera=2):
    for n in range(1, tentativas + 1):
        try:
            return funcao()
        except Exception as exc:
            print(f"[{nome}] tentativa {n}/{tentativas} falhou: {exc}", flush=True)
            if n == tentativas:
                raise
            time.sleep(espera * n)

def send_registration_to_supabase(form_data):
    headers = {"Content-Type": "application/json", "apikey": SUPABASE_API_KEY}
    payload = {
        "nome":          form_data.get("nome", ""),
        "cpf":           form_data.get("cpf", ""),
        "email":         form_data.get("email", ""),
        "telefone":      form_data.get("telefone", ""),
        "bairro":        form_data.get("bairro", ""),
        "curso":         form_data.get("curso", ""),
        "local":         form_data.get("local", ""),
        "turma":         form_data.get("turma", ""),
        "dias_aula":     form_data.get("dias_aula", ""),
        "horario":       form_data.get("horario", ""),
        "data_inicio":   form_data.get("data_inicio", ""),
        "encerramento":  form_data.get("encerramento", ""),
        "como_conheceu": form_data.get("como_conheceu", ""),
        "protocolo":     form_data.get("protocolo", ""),
    }
    return requests.post(SUPABASE_URL, json=payload, headers=headers, timeout=(5, 15))

def processar_inscricao_em_segundo_plano(dados, form_data):
    protocolo = dados[0]
    try:
        _com_tentativas("Planilha", lambda: append_to_sheet(dados))
        print(f"[Planilha] inscricao {protocolo} salva", flush=True)
    except Exception:
        traceback.print_exc()
        print("INSCRICAO_NAO_SALVA_PLANILHA " + json.dumps(dados, ensure_ascii=False), flush=True)
    try:
        resp = _com_tentativas("Supabase", lambda: send_registration_to_supabase(form_data))
        print(f"[Supabase] inscricao {protocolo} enviada: {resp.status_code}", flush=True)
    except Exception:
        traceback.print_exc()
        print(f"INSCRICAO_NAO_ENVIADA_SUPABASE {protocolo}", flush=True)

TEMPLATE_WIZARD = """
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Inscrição — Programa de Qualificação Profissional</title>
<style>
  :root {
    --cor-principal: #8b0000;
    --cor-hover: #6b0000;
    --cor-fundo: #f5f5f5;
    --cor-branco: #ffffff;
    --cor-texto: #333333;
    --cor-borda: #dddddd;
    --cor-sucesso: #2d6a4f;
    --cor-erro: #c0392b;
    --raio-borda: 8px;
    --sombra: 0 2px 10px rgba(0,0,0,0.1);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--cor-fundo); color: var(--cor-texto); min-height: 100vh; }
  .header { background: var(--cor-principal); color: white; padding: 20px; text-align: center; box-shadow: 0 2px 5px rgba(0,0,0,0.2); }
  .header h1 { font-size: 1.4rem; font-weight: 700; margin-bottom: 4px; }
  .header p  { font-size: 0.9rem; opacity: 0.85; }
  .hero { background: linear-gradient(135deg, var(--cor-principal) 0%, #5a0000 100%); color: white; padding: 40px 20px; text-align: center; }
  .hero h2 { font-size: 1.8rem; margin-bottom: 10px; }
  .hero p  { font-size: 1rem; opacity: 0.9; max-width: 600px; margin: 0 auto 20px; }
  .cursos-disponiveis { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin-top: 16px; }
  .curso-tag { background: rgba(255,255,255,0.2); border: 1px solid rgba(255,255,255,0.4); border-radius: 20px; padding: 6px 14px; font-size: 0.85rem; font-weight: 500; color: white; }
  .progress-bar { background: #e0e0e0; height: 6px; }
  .progress-fill { background: var(--cor-principal); height: 100%; transition: width 0.3s ease; }
  .steps-indicator { display: flex; justify-content: center; gap: 8px; padding: 16px; background: white; border-bottom: 1px solid var(--cor-borda); flex-wrap: wrap; }
  .step { display: flex; align-items: center; gap: 6px; font-size: 0.8rem; color: #999; }
  .step.active { color: var(--cor-principal); font-weight: 600; }
  .step.done   { color: var(--cor-sucesso); }
  .step-num { width: 24px; height: 24px; border-radius: 50%; border: 2px solid currentColor; display: flex; align-items: center; justify-content: center; font-size: 0.75rem; font-weight: 700; }
  .step.done .step-num { background: var(--cor-sucesso); color: white; border-color: var(--cor-sucesso); }
  .container { max-width: 650px; margin: 30px auto; padding: 0 16px 40px; }
  .card { background: white; border-radius: var(--raio-borda); box-shadow: var(--sombra); padding: 28px; }
  .card h3  { font-size: 1.2rem; color: var(--cor-principal); margin-bottom: 20px; padding-bottom: 10px; border-bottom: 2px solid var(--cor-principal); }
  .form-group { margin-bottom: 18px; }
  .form-group label { display: block; font-weight: 600; margin-bottom: 6px; font-size: 0.9rem; color: #555; }
  .form-group input, .form-group select { width: 100%; padding: 10px 14px; border: 1px solid var(--cor-borda); border-radius: var(--raio-borda); font-size: 0.95rem; transition: border-color 0.2s; background: white; }
  .form-group input:focus, .form-group select:focus { outline: none; border-color: var(--cor-principal); box-shadow: 0 0 0 3px rgba(139,0,0,0.1); }
  .btn { display: inline-block; padding: 12px 28px; border-radius: var(--raio-borda); font-size: 1rem; font-weight: 600; cursor: pointer; border: none; transition: all 0.2s; text-decoration: none; }
  .btn-primary { background: var(--cor-principal); color: white; width: 100%; text-align: center; margin-top: 8px; }
  .btn-primary:hover { background: var(--cor-hover); }
  .btn-secondary { background: #e0e0e0; color: #555; }
  .btn-secondary:hover { background: #c8c8c8; }
  .btn-row { display: flex; gap: 10px; margin-top: 10px; }
  .btn-row .btn { flex: 1; text-align: center; }
  .error-msg { background: #fdecea; border: 1px solid #f5c6cb; color: var(--cor-erro); padding: 10px 14px; border-radius: var(--raio-borda); margin-bottom: 16px; font-size: 0.9rem; }
  .review-row { display: flex; padding: 10px 0; border-bottom: 1px solid #f0f0f0; gap: 12px; }
  .review-row:last-child { border-bottom: none; }
  .review-label { font-weight: 600; color: #666; min-width: 130px; font-size: 0.88rem; }
  .review-value { color: var(--cor-texto); font-size: 0.95rem; flex: 1; }
  .opcao-card { border: 2px solid var(--cor-borda); border-radius: var(--raio-borda); padding: 14px 16px; margin-bottom: 10px; cursor: pointer; transition: all 0.2s; display: flex; align-items: flex-start; gap: 12px; }
  .opcao-card:hover { border-color: var(--cor-principal); background: #fff5f5; }
  .opcao-card input[type=radio] { margin-top: 4px; accent-color: var(--cor-principal); flex-shrink: 0; }
  .opcao-card label { cursor: pointer; flex: 1; }
  .opcao-titulo  { font-weight: 700; font-size: 0.95rem; color: var(--cor-principal); }
  .opcao-detalhe { font-size: 0.82rem; color: #666; margin-top: 2px; }
  .opcao-card.selected { border-color: var(--cor-principal); background: #fff5f5; }
  .alert-info { background: #e8f4fd; border: 1px solid #bee5eb; color: #0c5460; padding: 10px 14px; border-radius: var(--raio-borda); margin-bottom: 16px; font-size: 0.88rem; }
  @media (max-width: 480px) {
    .header h1 { font-size: 1.1rem; }
    .hero h2   { font-size: 1.3rem; }
    .card { padding: 18px; }
    .review-label { min-width: 100px; }
    .review-row { flex-direction: column; gap: 2px; }
  }
</style>
</head>
<body>
<div class="header">
  <h1>Programa de Qualificação Profissional</h1>
  <p>Prefeitura de Fortaleza — Secretaria Municipal do Trabalho e Empreendedorismo</p>
</div>
{% if etapa == "inicio" %}
<div class="hero">
  <h2>Cursos Gratuitos de Qualificação</h2>
  <p>Inscreva-se agora e garanta sua vaga em um dos nossos cursos profissionalizantes gratuitos.</p>
  <div class="cursos-disponiveis">
    {% for curso in cursos_ativos %}
    <span class="curso-tag">{{ curso.nome }}</span>
    {% endfor %}
  </div>
</div>
{% endif %}
<div class="progress-bar">
  <div class="progress-fill" style="width: {{ progresso }}%;"></div>
</div>
<div class="steps-indicator">
  <div class="step {{ 'active' if etapa=='inicio' else 'done' }}">
    <span class="step-num">{{ '✓' if etapa not in ['inicio'] else '1' }}</span> Início
  </div>
  <div class="step {{ 'active' if etapa=='dados' else ('done' if etapa in ['escolher','revisao'] else '') }}">
    <span class="step-num">{{ '✓' if etapa in ['escolher','revisao'] else '2' }}</span> Dados Pessoais
  </div>
  <div class="step {{ 'active' if etapa=='escolher' else ('done' if etapa=='revisao' else '') }}">
    <span class="step-num">{{ '✓' if etapa=='revisao' else '3' }}</span> Escolher Curso
  </div>
  <div class="step {{ 'active' if etapa=='revisao' else '' }}">
    <span class="step-num">4</span> Revisão
  </div>
</div>
<div class="container">
  <div class="card">
  {% if erro %}<div class="error-msg">⚠️ {{ erro }}</div>{% endif %}

  {% if etapa == "inicio" %}
    <h3>Bem-vindo(a)!</h3>
    <p style="margin-bottom:20px;color:#555;font-size:0.95rem;">Para se inscrever, clique no botão abaixo e preencha o formulário em poucos minutos.</p>
    <form method="post">
      <input type="hidden" name="etapa" value="inicio">
      <button type="submit" class="btn btn-primary">Iniciar Inscrição →</button>
    </form>

  {% elif etapa == "dados" %}
    <h3>Seus Dados Pessoais</h3>
    <form method="post" id="formDados">
      <input type="hidden" name="etapa" value="dados">
      <div class="form-group">
        <label>Nome Completo *</label>
        <input type="text" name="nome" value="{{ form.nome or '' }}" placeholder="Digite seu nome completo" required>
      </div>
      <div class="form-group">
        <label>CPF *</label>
        <input type="text" name="cpf" id="cpf" value="{{ form.cpf or '' }}" placeholder="000.000.000-00" maxlength="14" required>
      </div>
      <div class="form-group">
        <label>Telefone (WhatsApp) *</label>
        <input type="text" name="telefone" id="tel" value="{{ form.telefone or '' }}" placeholder="(00) 90000-0000" maxlength="15" required>
      </div>
      <div class="form-group">
        <label>E-mail *</label>
        <input type="email" name="email" value="{{ form.email or '' }}" placeholder="seuemail@gmail.com" required>
      </div>
      <div class="form-group">
        <label>Bairro *</label>
        <input type="text" name="bairro" value="{{ form.bairro or '' }}" placeholder="Nome do seu bairro" required>
      </div>
      <div class="form-group">
        <label>Como conheceu o programa? *</label>
        <select name="como_conheceu" required>
          <option value="">Selecione...</option>
          {% for op in como_conheceu_opcoes %}
          <option value="{{ op }}" {{ 'selected' if form.como_conheceu==op else '' }}>{{ op }}</option>
          {% endfor %}
        </select>
      </div>
      <div class="btn-row">
        <a href="{{ url_for('inicio') }}" class="btn btn-secondary">← Voltar</a>
        <button type="submit" class="btn btn-primary">Próximo →</button>
      </div>
    </form>

  {% elif etapa == "escolher" %}
    <h3>Escolha seu Curso</h3>
    <div class="alert-info">📌 Selecione uma das turmas disponíveis abaixo.</div>
    <form method="post">
      <input type="hidden" name="etapa" value="escolher">
      {% for op in opcoes %}
      <div class="opcao-card {{ 'selected' if form.opcao_id==op.id else '' }}" onclick="this.querySelector('input').checked=true;document.querySelectorAll('.opcao-card').forEach(c=>c.classList.remove('selected'));this.classList.add('selected');">
        <input type="radio" name="opcao_id" value="{{ op.id }}" {{ 'checked' if form.opcao_id==op.id else '' }}>
        <label>
          <div class="opcao-titulo">{{ op.curso }} — {{ op.local }}</div>
          <div class="opcao-detalhe">🗓 {{ op.dias_aula }} | ⏰ {{ op.horario }} | 📅 {{ op.data_inicio }} a {{ op.encerramento }}</div>
          <div class="opcao-detalhe" style="margin-top:4px;">{{ op.endereco_curso }}</div>
        </label>
      </div>
      {% endfor %}
      <div class="btn-row">
        <button type="submit" name="voltar" value="1" class="btn btn-secondary">← Voltar</button>
        <button type="submit" class="btn btn-primary">Próximo →</button>
      </div>
    </form>

  {% elif etapa == "revisao" %}
    <h3>Revise suas Informações</h3>
    <div class="alert-info">Confira os dados abaixo antes de confirmar sua inscrição.</div>
    <div class="review-row"><span class="review-label">Nome</span><span class="review-value">{{ form.nome }}</span></div>
    <div class="review-row"><span class="review-label">CPF</span><span class="review-value">{{ form.cpf }}</span></div>
    <div class="review-row"><span class="review-label">Telefone</span><span class="review-value">{{ form.telefone }}</span></div>
    <div class="review-row"><span class="review-label">E-mail</span><span class="review-value">{{ form.email }}</span></div>
    <div class="review-row"><span class="review-label">Bairro</span><span class="review-value">{{ form.bairro }}</span></div>
    <div class="review-row"><span class="review-label">Como conheceu</span><span class="review-value">{{ form.como_conheceu }}</span></div>
    <div class="review-row"><span class="review-label">Curso</span><span class="review-value">{{ form.curso }}</span></div>
    <div class="review-row"><span class="review-label">Local</span><span class="review-value">{{ form.local }}</span></div>
    <div class="review-row"><span class="review-label">Turma</span><span class="review-value">{{ form.turma }}</span></div>
    <div class="review-row"><span class="review-label">Dias</span><span class="review-value">{{ form.dias_aula }}</span></div>
    <div class="review-row"><span class="review-label">Horário</span><span class="review-value">{{ form.horario }}</span></div>
    <div class="review-row"><span class="review-label">Período</span><span class="review-value">{{ form.data_inicio }} a {{ form.encerramento }}</span></div>
    <div class="review-row"><span class="review-label">Endereço</span><span class="review-value">{{ form.endereco_curso }}</span></div>
    <form method="post">
      <input type="hidden" name="etapa" value="revisao">
      <div class="btn-row">
        <button type="submit" name="voltar" value="1" class="btn btn-secondary">← Voltar</button>
        <button type="submit" class="btn btn-primary">✅ Confirmar Inscrição</button>
      </div>
    </form>
  {% endif %}
  </div>
</div>
<script>
  function mascara(el, fn) { el.addEventListener('input', function() { this.value = fn(this.value); }); }
  function cpfMask(v) {
    v = v.replace(/\D/g,'');
    if(v.length>3)  v = v.slice(0,3)+'.'+v.slice(3);
    if(v.length>7)  v = v.slice(0,7)+'.'+v.slice(7);
    if(v.length>11) v = v.slice(0,11)+'-'+v.slice(11);
    return v.slice(0,14);
  }
  function telMask(v) {
    v = v.replace(/\D/g,'');
    if(v.length>2) v = '('+v.slice(0,2)+') '+v.slice(2);
    if(v.length>10) v = v.slice(0,10)+'-'+v.slice(10);
    return v.slice(0,15);
  }
  var cpfEl = document.getElementById('cpf');
  var telEl = document.getElementById('tel');
  if(cpfEl) mascara(cpfEl, cpfMask);
  if(telEl) mascara(telEl, telMask);
</script>
</body>
</html>
"""

TEMPLATE_CONFIRMACAO = """
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Inscrição Confirmada!</title>
<style>
  :root { --cor-principal: #8b0000; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Segoe UI', sans-serif; background: #f5f5f5; min-height: 100vh; display: flex; flex-direction: column; }
  .header { background: var(--cor-principal); color: white; padding: 20px; text-align: center; }
  .header h1 { font-size: 1.3rem; }
  .container { max-width: 600px; margin: 40px auto; padding: 0 16px; flex: 1; }
  .card { background: white; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); padding: 32px; text-align: center; }
  .icone-sucesso { font-size: 4rem; margin-bottom: 16px; }
  .card h2 { color: #2d6a4f; font-size: 1.6rem; margin-bottom: 10px; }
  .card p  { color: #555; margin-bottom: 8px; font-size: 0.95rem; }
  .protocolo { background: #f0f9f0; border: 1px solid #c3e6cb; border-radius: 8px; padding: 14px; margin: 20px 0; }
  .protocolo strong { font-size: 1.1rem; color: #2d6a4f; }
  .info-box { background: #fff8e1; border: 1px solid #ffe082; border-radius: 8px; padding: 14px; margin: 16px 0; text-align: left; font-size: 0.88rem; color: #555; }
  .info-box p { margin-bottom: 6px; }
  .review-row { display: flex; padding: 8px 0; border-bottom: 1px solid #f0f0f0; gap: 10px; text-align: left; }
  .review-label { font-weight: 600; color: #666; min-width: 110px; font-size: 0.85rem; }
  .review-value { color: #333; font-size: 0.9rem; flex: 1; }
  .btn-share { display: inline-block; background: #25D366; color: white; padding: 12px 24px; border-radius: 8px; text-decoration: none; font-weight: 600; margin-top: 20px; font-size: 0.95rem; }
  .btn-share:hover { background: #1ebe5d; }
</style>
</head>
<body>
<div class="header"><h1>Programa de Qualificação Profissional</h1></div>
<div class="container">
  <div class="card">
    <div class="icone-sucesso">🎉</div>
    <h2>Inscrição Confirmada!</h2>
    <p>Sua inscrição foi realizada com sucesso.</p>
    <div class="protocolo">
      <p style="font-size:0.85rem;color:#666;margin-bottom:4px;">Número do Protocolo:</p>
      <strong>{{ protocolo }}</strong>
    </div>
    <div class="info-box">
      <p>📌 <strong>Guarde seu número de protocolo</strong> para acompanhamento.</p>
      <p>📞 Em caso de dúvidas, entre em contato com a unidade do curso.</p>
    </div>
    <div style="text-align:left;">
      <div class="review-row"><span class="review-label">Nome</span><span class="review-value">{{ nome }}</span></div>
      <div class="review-row"><span class="review-label">Curso</span><span class="review-value">{{ curso }}</span></div>
      <div class="review-row"><span class="review-label">Local</span><span class="review-value">{{ local }}</span></div>
      <div class="review-row"><span class="review-label">Turma</span><span class="review-value">{{ turma }}</span></div>
      <div class="review-row"><span class="review-label">Dias</span><span class="review-value">{{ dias_aula }}</span></div>
      <div class="review-row"><span class="review-label">Horário</span><span class="review-value">{{ horario }}</span></div>
      <div class="review-row"><span class="review-label">Período</span><span class="review-value">{{ data_inicio }} a {{ encerramento }}</span></div>
      <div class="review-row"><span class="review-label">Endereço</span><span class="review-value">{{ endereco_curso }}</span></div>
    </div>
    <a href="{{ whatsapp_url }}" target="_blank" class="btn-share">📲 Compartilhar no WhatsApp</a>
  </div>
</div>
</body>
</html>
"""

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
    nums = re.sub(r'\D', '', cpf or "")
    if len(nums) != 11 or len(set(nums)) == 1:
        return "CPF inválido."
    for i in range(2):
        total = sum(int(nums[j]) * (10 + i - j) for j in range(9 + i))
        esperado = 0 if (total * 10 % 11) >= 10 else (total * 10 % 11)
        if esperado != int(nums[9 + i]):
            return "CPF inválido."
    return None

def validar_telefone(tel):
    nums = re.sub(r'\D', '', tel or "")
    if len(nums) < 10 or len(nums) > 11:
        return "Telefone inválido."
    ddd = nums[:2]
    if ddd not in VALID_DDDS:
        return f"DDD {ddd} inválido."
    return None

def validar_email(email):
    if not ALLOWED_EMAIL_PATTERN.match(email or ""):
        return "Use um e-mail Gmail, Hotmail, Outlook ou Yahoo."
    return None

def validar_dados_pessoais(form):
    erros = []
    e = validar_nome(form.get("nome", ""))
    if e: erros.append(e)
    e = validar_cpf(form.get("cpf", ""))
    if e: erros.append(e)
    e = validar_telefone(form.get("telefone", ""))
    if e: erros.append(e)
    e = validar_email(form.get("email", ""))
    if e: erros.append(e)
    if not form.get("bairro", "").strip():
        erros.append("Informe seu bairro.")
    if not form.get("como_conheceu", ""):
        erros.append("Informe como conheceu o programa.")
    return erros

@app.route("/", methods=["GET"])
def inicio():
    session.clear()
    return render_template_string(
        TEMPLATE_WIZARD,
        etapa="inicio",
        progresso=5,
        form={},
        erro=None,
        opcoes=COURSE_OPTIONS,
        como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
        cursos_ativos=ACTIVE_COURSE_CATALOG,
    )

@app.route("/inscricao", methods=["GET","POST"])
def inscricao_unica():
    if request.method == "GET":
        return redirect(url_for("inicio"))

    etapa_atual = request.form.get("etapa", "inicio")
    form_data   = dict(session.get("form_data", {}))
    erro        = None

    # ── VOLTAR ──────────────────────────────────────────────
    if request.form.get("voltar"):
        if etapa_atual == "escolher":
            return render_template_string(
                TEMPLATE_WIZARD, etapa="dados", progresso=35,
                form=form_data, erro=None,
                opcoes=COURSE_OPTIONS,
                como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
                cursos_ativos=ACTIVE_COURSE_CATALOG,
            )
        if etapa_atual == "revisao":
            return render_template_string(
                TEMPLATE_WIZARD, etapa="escolher", progresso=65,
                form=form_data, erro=None,
                opcoes=COURSE_OPTIONS,
                como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
                cursos_ativos=ACTIVE_COURSE_CATALOG,
            )

    # ── ETAPA: INICIO ────────────────────────────────────────
    if etapa_atual == "inicio":
        return render_template_string(
            TEMPLATE_WIZARD, etapa="dados", progresso=35,
            form=form_data, erro=None,
            opcoes=COURSE_OPTIONS,
            como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
            cursos_ativos=ACTIVE_COURSE_CATALOG,
        )

    # ── ETAPA: DADOS PESSOAIS ────────────────────────────────
    if etapa_atual == "dados":
        for campo in ("nome","cpf","telefone","email","bairro","como_conheceu"):
            form_data[campo] = request.form.get(campo, "").strip()
        erros = validar_dados_pessoais(form_data)
        if erros:
            erro = " | ".join(erros)
            return render_template_string(
                TEMPLATE_WIZARD, etapa="dados", progresso=35,
                form=form_data, erro=erro,
                opcoes=COURSE_OPTIONS,
                como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
                cursos_ativos=ACTIVE_COURSE_CATALOG,
            )
        session["form_data"] = form_data
        return render_template_string(
            TEMPLATE_WIZARD, etapa="escolher", progresso=65,
            form=form_data, erro=None,
            opcoes=COURSE_OPTIONS,
            como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
            cursos_ativos=ACTIVE_COURSE_CATALOG,
        )

    # ── ETAPA: ESCOLHER CURSO ────────────────────────────────
    if etapa_atual == "escolher":
        opcao_id = request.form.get("opcao_id", "").strip()
        if not opcao_id:
            erro = "Selecione uma turma."
            return render_template_string(
                TEMPLATE_WIZARD, etapa="escolher", progresso=65,
                form=form_data, erro=erro,
                opcoes=COURSE_OPTIONS,
                como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
                cursos_ativos=ACTIVE_COURSE_CATALOG,
            )
        form_data["opcao_id"] = opcao_id
        fill_form_data_from_selection(form_data)
        session["form_data"] = form_data
        return render_template_string(
            TEMPLATE_WIZARD, etapa="revisao", progresso=90,
            form=form_data, erro=None,
            opcoes=COURSE_OPTIONS,
            como_conheceu_opcoes=COMO_CONHECEU_OPCOES,
            cursos_ativos=ACTIVE_COURSE_CATALOG,
        )

    # ── ETAPA: REVISAO / CONFIRMAR ───────────────────────────
    if etapa_atual == "revisao":
        fill_form_data_from_selection(form_data)
        agora     = datetime.now(timezone.utc)
        protocolo = agora.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:6].upper()
        form_data["protocolo"] = protocolo
        cpf_limpo  = re.sub(r'\D', '', form_data.get("cpf", ""))
        tel_limpo  = re.sub(r'\D', '', form_data.get("telefone", ""))
        dados = [
            protocolo,
            agora.strftime("%d/%m/%Y %H:%M:%S"),
            form_data.get("nome", ""),
            cpf_limpo,
            tel_limpo,
            form_data.get("email", ""),
            form_data.get("bairro", ""),
            form_data.get("como_conheceu", ""),
            form_data.get("curso", ""),
            form_data.get("local", ""),
            form_data.get("turma", ""),
            form_data.get("dias_aula", ""),
            form_data.get("horario", ""),
            form_data.get("data_inicio", ""),
            form_data.get("encerramento", ""),
        ]
        session["confirmacao"] = {
            "protocolo":     protocolo,
            "nome":          form_data.get("nome", ""),
            "curso":         form_data.get("curso", ""),
            "local":         form_data.get("local", ""),
            "turma":         form_data.get("turma", ""),
            "dias_aula":     form_data.get("dias_aula", ""),
            "horario":       form_data.get("horario", ""),
            "data_inicio":   form_data.get("data_inicio", ""),
            "encerramento":  form_data.get("encerramento", ""),
            "endereco_curso":form_data.get("endereco_curso", ""),
        }
        BACKGROUND_EXECUTOR.submit(
            processar_inscricao_em_segundo_plano, dados, dict(form_data)
        )
        return redirect(url_for("confirmacao"))

    return redirect(url_for("inicio"))

@app.route("/confirmacao")
def confirmacao():
    conf = session.get("confirmacao")
    if not conf:
        return redirect(url_for("inicio"))
    home_url     = request.host_url.rstrip("/")
    whatsapp_url = build_whatsapp_share_url(home_url)
    return render_template_string(
        TEMPLATE_CONFIRMACAO,
        protocolo=conf["protocolo"],
        nome=conf["nome"],
        curso=conf["curso"],
        local=conf["local"],
        turma=conf["turma"],
        dias_aula=conf["dias_aula"],
        horario=conf["horario"],
        data_inicio=conf["data_inicio"],
        encerramento=conf["encerramento"],
        endereco_curso=conf["endereco_curso"],
        whatsapp_url=whatsapp_url,
    )

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

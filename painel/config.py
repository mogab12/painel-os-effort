from __future__ import annotations

import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def _carregar_env():
    arq = RAIZ / ".env"
    if not arq.exists():
        return
    for linha in arq.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        k, v = linha.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_carregar_env()


def env(nome: str, padrao: str | None = None) -> str | None:
    return os.environ.get(nome, padrao)


def env_bool(nome: str, padrao: bool) -> bool:
    v = os.environ.get(nome)
    return padrao if v is None else v.strip().lower() in ("1", "true", "sim", "yes", "on")


EFFORT_URL = env("EFFORT_URL", "https://huusp.globalthings.net").rstrip("/")
EFFORT_USUARIO = env("EFFORT_USUARIO", "")
EFFORT_SENHA = env("EFFORT_SENHA", "")
EFFORT_LIBERAR_ACESSO = env_bool("EFFORT_LIBERAR_ACESSO", True)
EFFORT_EMPRESA = env("EFFORT_EMPRESA", "Manutenção de Equipamentos")
HEADLESS = env_bool("HEADLESS", True)

BANCO = Path(env("BANCO", str(RAIZ / "dados" / "painel.db")))
REGRAS = Path(env("REGRAS", str(RAIZ / "regras.yaml")))

# cron, horário de Brasília
AGENDA_CRON = env("AGENDA_CRON", "0 7,13 * * 1-5")
FUSO = env("FUSO", "America/Sao_Paulo")

# registro mensal dos cadastros (painel/snapshot.py): dia 1, às 2h
SNAPSHOT_CRON = env("SNAPSHOT_CRON", "0 2 1 * *")
SNAPSHOTS = Path(env("SNAPSHOTS", str(BANCO.parent / "snapshots")))
SNAPSHOT_ANEXOS = env_bool("SNAPSHOT_ANEXOS", False)  # baixar PDFs anexos: ainda não implementado
SNAPSHOT_OS_MAX_MIN = int(env("SNAPSHOT_OS_MAX_MIN", "180"))  # tempo máximo lendo detalhe de OS por rodada
SNAPSHOT_MANTER = int(env("SNAPSHOT_MANTER", "2"))  # registros guardados; no seguinte, o mais antigo é apagado

# vazio = sem senha
SENHA_PAINEL = env("SENHA_PAINEL", "")

# avisos por e-mail de pendências expiradas (painel/emails.py); regras em emails.yaml, endereços em destinatarios.yaml
EMAIL_ATIVO = env_bool("EMAIL_ATIVO", False)            # o agendador só envia com isto ligado
EMAIL_CRON = env("EMAIL_CRON", "30 7 * * 1-5")           # depois da coleta das 7h
EMAIL_TESTE = env("EMAIL_TESTE", "")                    # preenchido: tudo vai só para este endereço
EMAILS = Path(env("EMAILS", str(RAIZ / "emails.yaml")))
DESTINATARIOS = Path(env("DESTINATARIOS", str(RAIZ / "destinatarios.yaml")))
SMTP_HOST = env("SMTP_HOST", "")
SMTP_PORTA = int(env("SMTP_PORTA", "587"))
SMTP_USUARIO = env("SMTP_USUARIO", "")
SMTP_SENHA = env("SMTP_SENHA", "")
SMTP_REMETENTE = env("SMTP_REMETENTE", "") or SMTP_USUARIO
SMTP_SEGURANCA = env("SMTP_SEGURANCA", "starttls")      # starttls (587), ssl (465) ou nenhuma (relay interno)
PAINEL_URL = env("PAINEL_URL", "")                      # link para o painel no e-mail

# indicadores gerenciais mensais (painel/indicadores.py) — EM TESTE: só rodam com --teste e gravam num banco separado
INDICADORES_TESTE = env_bool("INDICADORES_TESTE", False)   # mostra a aba "Indicadores (teste)" no painel
INDICADORES = Path(env("INDICADORES", str(RAIZ / "indicadores.yaml")))
BANCO_TESTE = Path(env("BANCO_TESTE", str(BANCO.parent / "teste" / "painel_teste.db")))

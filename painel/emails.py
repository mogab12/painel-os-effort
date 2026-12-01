"""Avisos por e-mail de pendências com prazo expirado.

Lê a última coleta de OS (não acessa o Effort), aplica as regras de emails.yaml e manda um e-mail por
destinatário por dia, com todas as OS dele. Endereços em destinatarios.yaml (fora do Git).

    python -m painel.emails --previa       # só gera as páginas em dados/emails/, não envia
    python -m painel.emails --agora        # envia (uma vez por dia por destinatário; --forcar repete)

Com EMAIL_TESTE no .env, tudo vai só para esse endereço, com o assunto marcado [TESTE] e a indicação de
quem receberia.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import logging
import smtplib
import ssl
import sys
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import pandas as pd
import yaml

from . import config
from .banco import Banco
from .historico_os import sem_prefixo
from .regras import Regras, classificar

log = logging.getLogger(__name__)


@dataclass
class Aviso:
    regra: str              # nome da regra em emails.yaml
    destino: str            # técnico (nome no Effort) ou grupo
    para: list[str]         # endereços; vazio = sem endereço cadastrado
    itens: pd.DataFrame = field(repr=False)
    tecnico: bool = False   # aviso para o próprio técnico (a coluna Técnico some)


# --------------------------------------------------------------------------- regras
def carregar_regras(caminho: Path = config.EMAILS) -> list[dict]:
    dados = yaml.safe_load(Path(caminho).read_text(encoding="utf-8")) or {}
    return dados.get("avisos", [])


def carregar_destinatarios(caminho: Path = config.DESTINATARIOS) -> dict:
    if not Path(caminho).exists():
        return {"tecnicos": {}, "grupos": {}}
    dados = yaml.safe_load(Path(caminho).read_text(encoding="utf-8")) or {}
    lista = lambda v: [v] if isinstance(v, str) else list(v or [])
    return {"tecnicos": {str(k).strip().upper(): lista(v) for k, v in (dados.get("tecnicos") or {}).items()},
            "grupos": {str(k).strip(): lista(v) for k, v in (dados.get("grupos") or {}).items()}}


def montar_avisos(df: pd.DataFrame, regras_email: list[dict], dest: dict) -> list[Aviso]:
    """df: OS classificadas (regras.classificar). Devolve um aviso por (regra, destinatário) com itens."""
    vencidas = df[df["expirada"]].assign(vencida_ha=-df["dias_para_vencer"])
    avisos = []
    for r in regras_email:
        grupos = r.get("depende_de", "todos")
        sel = vencidas if grupos == "todos" else vencidas[vencidas["depende_de"].isin(grupos)]
        sel = sel[sel["vencida_ha"] >= int(r.get("expirada_ha_dias", 0))].sort_values("vencida_ha", ascending=False)
        if sel.empty:
            continue
        if r["para"] == "tecnico":
            for nome, g in sel.groupby("responsavel"):
                avisos.append(Aviso(r["nome"], nome, dest["tecnicos"].get(str(nome).strip().upper(), []), g, tecnico=True))
        else:
            avisos.append(Aviso(r["nome"], r["para"], dest["grupos"].get(r["para"], []), sel))
    return avisos


# --------------------------------------------------------------------------- conteúdo
CSS = ("body{margin:0;background:#efefef;font:12px/1.4 Tahoma,Arial,sans-serif;color:#000}"
       ".j{max-width:900px;margin:12px auto;background:#fff;border:1px solid #ccc}"
       ".t{background:#fff;border-bottom:1px solid #ccc;padding:10px 12px;font:600 20px Arial,sans-serif;color:#ff8728}"
       "h1{color:#ff8728;font:bold 15px Tahoma,Arial,sans-serif;margin:0;padding:10px 12px 4px}"
       "p{margin:6px 12px}.s{color:#575757}table{border-collapse:collapse;width:100%;font-size:11.5px;color:#575757}"
       "th{background:#888;color:#fff;font-weight:normal;text-align:left;padding:4px 8px}"
       "td{padding:4px 8px;border-bottom:1px solid #808080;vertical-align:top}"
       ".v{background:#8b0000;color:#fff;font-weight:bold;padding:1px 6px;white-space:nowrap}"
       ".r{color:#575757;font-size:11px;padding:10px 12px}")


def _e(v) -> str:
    return html.escape("" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v))


def _primeiro_nome(nome: str) -> str:
    p = str(nome).split()
    return p[0].capitalize() if p else ""


def assunto(a: Aviso) -> str:
    n = len(a.itens)
    return f"[Painel MEH] {a.regra}: {n} OS"


def corpo_html(a: Aviso, teste: bool = False) -> str:
    n = len(a.itens)
    saudacao = f"Olá, {_e(_primeiro_nome(a.destino))}." if a.tecnico else "Olá."
    aviso_teste = (f"<p style='background:#fff3cd;border:1px solid #e0c060;padding:6px 8px'><b>TESTE.</b> Este e-mail iria para "
                   f"<b>{_e(', '.join(a.para) or 'ninguém: sem endereço cadastrado em destinatarios.yaml')}</b> "
                   f"({_e(a.destino)}).</p>") if teste else ""
    colunas = ["OS", "TAG", "Equipamento", "Setor", "Pendência", "Prazo", "Vencida há"] + \
              ([] if a.tecnico else ["Técnico"]) + ["Ação sugerida"]
    linhas = []
    for r in a.itens.itertuples():
        cel = [r.os, r.codigo, r.equipamento, r.setor, sem_prefixo(r.ultima_pendencia), str(r.pendencia_prazo or "")[:10],
               f"<span class='v'>{int(r.vencida_ha)} dia{'s' if int(r.vencida_ha) != 1 else ''}</span>"] + \
              ([] if a.tecnico else [r.responsavel]) + [r.acao_sugerida]
        linhas.append("<tr>" + "".join(f"<td{' style=\'white-space:nowrap\'' if i < 2 else ''}>"
                                       f"{c if str(c).startswith('<span') else _e(c)}</td>" for i, c in enumerate(cel)) + "</tr>")
    link = f"<p><a href='{_e(config.PAINEL_URL)}'>Abrir o painel</a></p>" if config.PAINEL_URL else ""
    return (f"<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'><style>{CSS}</style></head><body>"
            f"<div class='j'><div class='t'>Painel MEH</div><h1>{_e(a.regra)}</h1>{aviso_teste}"
            f"<p>{saudacao} Há {n} OS com o prazo da pendência vencido, "
            f"da mais atrasada para a mais recente:</p>"
            f"<table><thead><tr>{''.join(f'<th>{c}</th>' for c in colunas)}</tr></thead><tbody>{''.join(linhas)}</tbody></table>"
            f"{link}<p class='r'>Aviso automático do painel de OS da Manutenção de Equipamentos Hospitalares, "
            f"a partir da coleta do Effort. Não responda este e-mail.</p></div></body></html>")


def corpo_texto(a: Aviso) -> str:
    linhas = [f"{a.regra}", "", f"{len(a.itens)} OS com o prazo da pendência vencido:", ""]
    for r in a.itens.itertuples():
        linhas.append(f"OS {r.os} | {r.codigo} {r.equipamento} | {sem_prefixo(r.ultima_pendencia)} | "
                      f"vencida há {int(r.vencida_ha)} dias | {r.acao_sugerida}")
    return "\n".join(linhas + ["", "Aviso automático do painel de OS da MEH."])


def mensagem(a: Aviso, para: list[str], teste: bool) -> EmailMessage:
    m = EmailMessage()
    m["Subject"] = ("[TESTE] " if teste else "") + assunto(a)
    m["From"] = formataddr(("Painel MEH", config.SMTP_REMETENTE))
    m["To"] = ", ".join(para)
    m["Message-ID"] = make_msgid(domain=(config.SMTP_REMETENTE.split("@")[-1] or None) if config.SMTP_REMETENTE else None)
    m.set_content(corpo_texto(a))
    m.add_alternative(corpo_html(a, teste), subtype="html")
    return m


# --------------------------------------------------------------------------- envio
def _smtp():
    if not (config.SMTP_HOST and config.SMTP_REMETENTE):
        raise RuntimeError("Defina SMTP_HOST e SMTP_REMETENTE (ou SMTP_USUARIO) no .env.")
    ctx = ssl.create_default_context()
    if config.SMTP_SEGURANCA == "ssl":
        s = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORTA, context=ctx, timeout=60)
    else:
        s = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORTA, timeout=60)
        if config.SMTP_SEGURANCA == "starttls":
            s.starttls(context=ctx)
    if config.SMTP_USUARIO:
        s.login(config.SMTP_USUARIO, config.SMTP_SENHA)
    return s


def avisos_do_dia(banco: Banco, hoje: dt.date | None = None) -> tuple[list[Aviso], dict]:
    coleta = banco.ultima_coleta()
    if not coleta:
        raise RuntimeError("Ainda não há coleta de OS concluída.")
    df = classificar(banco.os_da_coleta(coleta["id"]), Regras.carregar(config.REGRAS), hoje)
    return montar_avisos(df, carregar_regras(), carregar_destinatarios()), coleta


def executar(forcar: bool = False, previa: bool = False, hoje: dt.date | None = None) -> int:
    banco = Banco(config.BANCO)
    hoje = hoje or dt.date.today()
    avisos, coleta = avisos_do_dia(banco, hoje)
    idade = dt.datetime.now() - dt.datetime.fromisoformat(coleta["fim"] or coleta["inicio"])
    if idade > dt.timedelta(days=2) and not previa:
        log.error("A última coleta é de %s; e-mails não enviados para não avisar com dados velhos.", coleta["inicio"])
        return 1
    teste = bool(config.EMAIL_TESTE)
    log.info("%s aviso(s) a partir da coleta %s.%s", len(avisos), coleta["id"], " Modo teste: tudo para " + config.EMAIL_TESTE if teste else "")
    if previa:
        pasta = config.BANCO.parent / "emails"
        pasta.mkdir(parents=True, exist_ok=True)
        for i, a in enumerate(avisos, 1):
            (pasta / f"{i:02d} {a.destino}.html".replace("/", "-")).write_text(corpo_html(a, teste=True), encoding="utf-8")
        log.info("Prévias em %s.", pasta)
        return 0
    enviados, s = 0, None
    try:
        for a in avisos:
            para = [config.EMAIL_TESTE] if teste else a.para
            if not para:
                log.warning("Sem endereço para %s (%s); aviso não enviado.", a.destino, a.regra)
                banco.registrar_email(hoje, a.regra, a.destino, "", len(a.itens), "sem endereço")
                continue
            if not forcar and banco.email_enviado(hoje, a.regra, a.destino, teste):
                log.info("%s / %s: já enviado hoje.", a.regra, a.destino)
                continue
            try:
                s = s or _smtp()
                s.send_message(mensagem(a, para, teste))
                banco.registrar_email(hoje, a.regra, a.destino, ", ".join(para), len(a.itens), "teste" if teste else "enviado")
                enviados += 1
                log.info("Enviado: %s / %s -> %s (%s OS).", a.regra, a.destino, ", ".join(para), len(a.itens))
            except (smtplib.SMTPException, OSError) as e:
                banco.registrar_email(hoje, a.regra, a.destino, ", ".join(para), len(a.itens), "erro", str(e))
                log.error("Falha ao enviar %s / %s: %s", a.regra, a.destino, e)
                if isinstance(e, (smtplib.SMTPAuthenticationError, smtplib.SMTPConnectError, OSError)):
                    return 1   # problema no servidor de e-mail: não adianta tentar os outros
    finally:
        if s:
            try:
                s.quit()
            except smtplib.SMTPException:
                pass
    log.info("%s e-mail(s) enviado(s).", enviados)
    return 0


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Avisos por e-mail de pendências expiradas")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--agora", action="store_true", help="envia agora")
    g.add_argument("--previa", action="store_true", help="só gera as páginas em dados/emails/")
    ap.add_argument("--forcar", action="store_true", help="envia de novo mesmo que já tenha ido hoje")
    a = ap.parse_args(argv)
    sys.exit(executar(forcar=a.forcar, previa=a.previa))


if __name__ == "__main__":
    main()

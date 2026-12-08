"""Indicadores gerenciais mensais da Engenharia Clínica — VERSÃO DE TESTE.

Só roda com --teste e nunca escreve no banco de produção: copia o banco (aberto só para leitura) para
dados/teste/painel_teste.db, calcula os indicadores a partir do que o registro mensal já guarda (OS fechadas,
detalhe e atividades das OS, OS abertas, equipamentos e contratos) e grava ali as tabelas kpi_mensal e
kpi_ranking, mais o relatório do mês em Excel. Parâmetros e metas em indicadores.yaml.

    python -m painel.indicadores --teste                 # últimos 24 meses, relatório do último mês completo
    python -m painel.indicadores --teste --meses 36 --ref 2026-10
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

import pandas as pd
import yaml

from . import config
from .equipamentos import PADRAO as EQ_PADRAO
from .equipamentos import para_leitura
from .equipamentos import tabelas as tabelas_equipamentos
from .regras import Regras, normalizar

PADRAO = {
    "metas": {}, "preventiva_tolerancia_dias": 30, "reincidencia_dias": 30, "tecnicos_fte": 0,
    "prazo_restabelecimento_dias": {"ALTA": 2, "MEDIA": 5, "BAIXA": 10, "SEM": 10},
    "nao_falha": {"causas": [], "defeitos": []}, "custo_hora_tecnico": 0,
    "criticidades_disponibilidade": ["ALTA"], "causas_de_uso": ["ERRO OPERACIONAL", "FALHA HUMANA"],
    "tags_coletivas": {"termos": ["DIVERSOS", "GENERICO"], "min_setores": 5, "incluir": []},
    "ranking_tamanho": 15,
    "custo_suspeito_os": 1_000_000,
    "painel": {"principais": ["disponibilidade_estimada", "mttr_d", "cumprimento_preventivas_3m",
                              "backlog_corretivas", "reincidencia", "custo_total"],
               "detalhe": True},
    "equipamentos": EQ_PADRAO,
}

# id: (seção, nome, unidade)
INDICADORES = {
    "corretivas_abertas": ("Execução", "Corretivas abertas", "n"),
    "corretivas_fechadas": ("Execução", "Corretivas fechadas", "n"),
    "backlog_corretivas": ("Execução", "Corretivas em aberto no fim do mês", "n"),
    "preventivas_abertas": ("Execução", "Preventivas abertas", "n"),
    "preventivas_fechadas": ("Execução", "Preventivas fechadas", "n"),
    "backlog_preventivas": ("Execução", "Preventivas em aberto no fim do mês", "n"),
    "cumprimento_preventivas": ("Execução", "Cumprimento das preventivas no prazo", "pct"),
    "cumprimento_preventivas_3m": ("Execução", "Cumprimento das preventivas no prazo (3 meses)", "pct"),
    "pct_corretivas": ("Execução", "Índice de corretivas (corretivas ÷ corretivas + preventivas fechadas)", "pct"),
    "fluxo_os": ("Execução", "Fluxo de OS (fechadas ÷ abertas)", "pct"),
    "os_por_tecnico": ("Execução", "OS fechadas por técnico", "n1"),
    "equipamentos_por_tecnico": ("Execução", "Equipamentos ativos por técnico (cadastro atual)", "n"),
    "cobertura_plano": ("Execução", "Cobertura do plano de preventiva (criticidade alta/média, cadastro atual)", "pct"),
    "tempo_resposta_h": ("Tempo", "Tempo médio de resposta", "horas"),
    "mttr_d": ("Tempo", "MTTR (tempo médio de restabelecimento)", "dias"),
    "ttr_p90_d": ("Tempo", "Restabelecimento: 90% em até", "dias"),
    "mantenabilidade": ("Tempo", "Mantenabilidade (restabelecidas no prazo)", "pct"),
    "pendencia_dias": ("Tempo", "Dias parados em pendência", "dias"),
    "pct_pendencia_externa": ("Tempo", "Tempo em pendência que depende de fora da MEH", "pct"),
    "reincidencia": ("Falhas", "Reincidência (30 dias)", "pct"),
    "pct_causa_uso": ("Falhas", "Corretivas por erro de uso", "pct"),
    "custo_pecas": ("Custos", "Peças", "R$"),
    "custo_servicos_externos": ("Custos", "Serviços externos lançados na OS", "R$"),
    "horas_tecnicas": ("Custos", "Horas de técnicos lançadas", "horas"),
    "custo_mao_de_obra": ("Custos", "Mão de obra (horas x custo-hora)", "R$"),
    "custo_contratos": ("Custos", "Contratos (rateio da vigência)", "R$"),
    "custo_total": ("Custos", "Custo total", "R$"),
    "custo_medio_os": ("Custos", "Custo médio por OS com custo lançado", "R$"),
    "disponibilidade_estimada": ("Disponibilidade", "Disponibilidade dos críticos", "pct"),
    "downtime_h": ("Disponibilidade", "Downtime dos críticos", "horas"),
    "disp_fonte_real": ("Disponibilidade", "Paradas medidas pelo registro de parada/retorno", "pct"),
    "qual_parada": ("Qualidade do dado", "Corretivas com parada e retorno preenchidos", "pct"),
    "qual_causa": ("Qualidade do dado", "Corretivas com causa registrada", "pct"),
    "qual_custo": ("Qualidade do dado", "Corretivas com algum custo lançado", "pct"),
}
SECOES = ["Execução", "Tempo", "Falhas", "Custos", "Disponibilidade", "Qualidade do dado"]
RANKINGS = {"causas": "Causas das corretivas", "motivos_pendencia": "Onde as OS ficam paradas"}
ACOES = ("servico", "ocorrenciaservico")   # as ocorrências "solucionada" e simples levam a data da abertura (defeito relatado)
OCORRENCIAS = ("ocorrenciaservico", "ocorrenciasolucionada", "ocorrencia")

ESQUEMA_TESTE = """
DROP TABLE IF EXISTS kpi_mensal;
DROP TABLE IF EXISTS kpi_ranking;
DROP TABLE IF EXISTS kpi_execucao;
CREATE TABLE kpi_mensal (referencia TEXT, indicador TEXT, recorte TEXT, valor REAL, numerador REAL,
                         denominador REAL, PRIMARY KEY (referencia, indicador, recorte));
CREATE TABLE kpi_ranking (referencia TEXT, ranking TEXT, dados TEXT, PRIMARY KEY (referencia, ranking));
CREATE TABLE kpi_execucao (calculado_em TEXT, corte TEXT, relatorio TEXT, meses TEXT);
"""


# ---------- leitura ----------

def _mesclar(padrao: dict, cfg: dict) -> dict:
    """Junta o yaml com o padrão; nas seções com subchaves, o que faltar no yaml vem do padrão."""
    r = dict(padrao)
    for k, v in cfg.items():
        r[k] = _mesclar(padrao[k], v) if isinstance(v, dict) and isinstance(padrao.get(k), dict) and k != "metas" else v
    return r


def carregar_cfg(caminho: str | Path) -> dict:
    p = Path(caminho)
    cfg = (yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None) or {}
    if "retorno_dias" in cfg and "reincidencia_dias" not in cfg:     # nome usado por um tempo
        cfg["reincidencia_dias"] = cfg.pop("retorno_dias")
    return _mesclar(PADRAO, cfg)


def _dt(s: pd.Series) -> pd.Series:
    s = s.astype("string").fillna("").str.strip()
    com_hora = pd.to_datetime(s, format="%d/%m/%Y %H:%M", errors="coerce")
    return com_hora.fillna(pd.to_datetime(s, format="%d/%m/%Y", errors="coerce"))


def _reais(s: pd.Series) -> pd.Series:
    s = s.astype("string").fillna("").str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    return pd.to_numeric(s, errors="coerce").fillna(0.0)


def _horas(s: pd.Series) -> pd.Series:
    p = s.astype("string").fillna("").str.extract(r"^\s*(\d+):(\d{2})")
    return (pd.to_numeric(p[0], errors="coerce") + pd.to_numeric(p[1], errors="coerce") / 60).fillna(0.0)


def _chave_modelo(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip().upper()


def ler_banco(caminho: str | Path) -> dict[str, pd.DataFrame]:
    con = sqlite3.connect(f"file:{Path(caminho)}?mode=ro", uri=True)
    try:
        q = lambda sql: pd.read_sql_query(sql, con).astype("string")
        # bancos antigos podem não ter as colunas novas do cadastro: vêm vazias
        tem = {r[1] for r in con.execute("PRAGMA table_info(hist_equipamentos)")}
        cols_eq = ", ".join(c if c in tem else f"NULL AS {c}" for c in (
            "tag", "descricao", "modelo", "fabricante", "setor", "criticidade", "tem_plano", "tem_contrato", "situacao",
            "inativo"))
        return {
            "fech": q("SELECT os, tag, equipamento, setor, tipo, abertura, fechamento FROM hist_os_fechadas"),
            "abertas": q("SELECT os, tag, equipamento, setor, tipo, abertura, lido_em FROM os_abertas"),
            "det": q("SELECT os, abertura, fechamento, parada, funcionamento FROM os_detalhe"),
            "ativ": q("SELECT os, tipo, data, descricao, fechada_em, causa, quantidade, valor_total FROM os_atividades"
                      " WHERE tipo IN ('servico','servicoexterno','peca','pendenciaconcluida','pendencia',"
                      "'ocorrenciaservico','ocorrenciasolucionada','ocorrencia')"),
            "equip": q(f"SELECT {cols_eq} FROM hist_equipamentos WHERE ate IS NULL"),
            "contratos": q("SELECT numero, fornecedor, vigencia_inicio, vigencia_fim, valor FROM hist_contratos"),
        }
    finally:
        con.close()


def preparar(brutos: dict[str, pd.DataFrame], regras: Regras, cfg: dict) -> dict:
    """Monta as tabelas já tipadas que os indicadores usam. Tudo o que não depende do mês é feito aqui, uma vez."""
    fech, abertas, det, ativ = brutos["fech"], brutos["abertas"], brutos["det"], brutos["ativ"]
    equip = brutos["equip"].copy()
    for c in ("tem_contrato", "situacao"):
        if c not in equip:
            equip[c] = pd.Series(pd.NA, index=equip.index, dtype="string")
    genericos = {normalizar(c) for c in regras.bruto.get("codigos_genericos", [])}

    so_abertas = abertas[~abertas["os"].isin(fech["os"])].drop(columns="lido_em").assign(fechamento="")
    u = pd.concat([fech.assign(aberta=False), so_abertas.assign(aberta=True)], ignore_index=True)
    u = u.drop_duplicates("os")
    d = det.drop_duplicates("os").set_index("os")
    u["tipo"] = u["tipo"].map(normalizar)
    u["abertura_dt"] = _dt(u["os"].map(d["abertura"])).fillna(_dt(u["abertura"]))
    fech_det = _dt(u["os"].map(d["fechamento"])).fillna(_dt(u["fechamento"]))
    u["fechamento_dt"] = fech_det.where(~u["aberta"])
    u["parada_dt"] = _dt(u["os"].map(d["parada"]))
    u["funcionamento_dt"] = _dt(u["os"].map(d["funcionamento"]))
    u["tag"] = u["tag"].fillna("").str.strip()
    col = cfg["tags_coletivas"]
    termos = [normalizar(t) for t in col.get("termos", [])]
    por_nome = u.loc[u["equipamento"].fillna("").map(normalizar).map(lambda e: any(t in e for t in termos)), "tag"]
    setores = u.groupby("tag")["setor"].nunique()
    coletivas = (set(por_nome) | set(setores[setores >= int(col.get("min_setores", 5))].index)
                 | {normalizar(t) for t in col.get("incluir", [])} | genericos)
    u["tag_valida"] = (u["tag"] != "") & ~u["tag"].isin(coletivas) & ~u["tag"].map(normalizar).isin(coletivas)
    equip["criticidade"] = equip["criticidade"].fillna("").map(normalizar).replace("", "SEM")
    crit = equip.drop_duplicates("tag").set_index("tag")["criticidade"]
    u["criticidade"] = u["tag"].map(crit).astype("string").fillna("SEM")
    u["modelo"] = u["equipamento"].map(_chave_modelo)

    # ações registradas na OS
    ativ = ativ.copy()
    ativ["data_dt"] = _dt(ativ["data"])
    primeira = ativ[ativ["tipo"].isin(ACOES)].groupby("os")["data_dt"].min()
    u["primeira_acao_dt"] = pd.Series(primeira.reindex(u["os"]).to_numpy(), index=u.index, dtype="datetime64[ns]")
    ativ["valor"] = _reais(ativ["valor_total"])
    custo = ativ[ativ["tipo"].isin(["peca", "servicoexterno"])].pivot_table(
        index="os", columns="tipo", values="valor", aggfunc="sum", fill_value=0.0)
    for c in ("peca", "servicoexterno"):
        u[f"custo_{c}"] = u["os"].map(custo[c] if c in custo else pd.Series(dtype=float)).fillna(0.0)
    # valor absurdo numa OS (erro de digitação, ex. R$ 24.673.160 no lugar de 24.673,16) fica fora das contas
    lim = float(cfg.get("custo_suspeito_os") or 0)
    custo_os = u["custo_peca"] + u["custo_servicoexterno"]
    susp = custo_os >= lim if lim else pd.Series(False, index=u.index)
    suspeitos = u.loc[susp, ["os", "tag", "equipamento"]].assign(valor=custo_os[susp])
    u.loc[susp, ["custo_peca", "custo_servicoexterno"]] = 0.0
    horas = ativ[ativ["tipo"] == "servico"].assign(h=lambda x: _horas(x["quantidade"])).groupby("os")["h"].sum()
    u["horas"] = u["os"].map(horas).fillna(0.0)
    causas = ativ[ativ["tipo"].isin(OCORRENCIAS) & (ativ["causa"].fillna("") != "")]
    causas = causas.assign(causa=causas["causa"].str.strip().str.upper())[["os", "causa"]].drop_duplicates()
    u["tem_causa"] = u["os"].isin(causas["os"])
    uso = {normalizar(c) for c in cfg["causas_de_uso"]}
    u["causa_uso"] = u["os"].isin(causas.loc[causas["causa"].map(normalizar).isin(uso), "os"])
    # defeito relatado na abertura (ex. "ACESSÓRIO DANIFICADO", "VAZAMENTO")
    oc = ativ[ativ["tipo"].isin(("ocorrenciasolucionada", "ocorrencia")) & (ativ["descricao"].fillna("").str.strip() != "")]
    defeitos = oc.assign(descricao=oc["descricao"].str.strip().str.upper())[["os", "descricao"]].drop_duplicates()
    # falha = corretiva que não tem causa nem defeito da lista nao_falha (acompanhamento, instalação, dúvidas...)
    nf = cfg.get("nao_falha") or {}
    nf_c, nf_d = ({normalizar(x) for x in nf.get(k) or []} for k in ("causas", "defeitos"))
    nao = set(causas.loc[causas["causa"].map(normalizar).isin(nf_c), "os"]) | \
        set(defeitos.loc[defeitos["descricao"].map(normalizar).isin(nf_d), "os"])
    u["falha"] = (u["tipo"] == "CORRETIVA") & ~u["os"].isin(nao)

    # retorno: corretiva aberta até N dias depois de fechar outra corretiva no mesmo equipamento (não exige o mesmo defeito)
    cor = u[(u["tipo"] == "CORRETIVA") & u["tag_valida"] & u["abertura_dt"].notna()]
    esq = cor[["os", "tag", "abertura_dt"]].sort_values("abertura_dt")
    dir_ = (cor.dropna(subset=["fechamento_dt"])[["tag", "fechamento_dt"]]
            .rename(columns={"fechamento_dt": "anterior_fech"}).sort_values("anterior_fech"))
    m = pd.merge_asof(esq, dir_, left_on="abertura_dt", right_on="anterior_fech", by="tag", direction="backward")
    m = m[(m["abertura_dt"] - m["anterior_fech"]) <= pd.Timedelta(days=cfg["reincidencia_dias"])]
    u["reincidente"] = u["os"].isin(m["os"])

    # pendências concluídas, com quem precisava agir
    pend = ativ[ativ["tipo"] == "pendenciaconcluida"].copy()
    pend["inicio"], pend["fim"] = pend["data_dt"], _dt(pend["fechada_em"])
    pend = pend.dropna(subset=["inicio", "fim"])
    pend["dias"] = ((pend["fim"] - pend["inicio"]).dt.total_seconds() / 86400).clip(lower=0)
    pend["motivo"] = pend["descricao"].fillna("").str.replace(r"^\s*\([^)]*\)\s*", "", regex=True).str.strip()
    pend["quem"] = pend["descricao"].map(lambda p: regras.regra_pendencia(p)[0]["depende_de"])

    # contratos sem as repetições " (2)" da exportação
    ct = brutos["contratos"].copy()
    ct["numero"] = ct["numero"].str.replace(r" \(\d+\)$", "", regex=True).str.strip()
    ct = ct.drop_duplicates(["numero", "fornecedor", "vigencia_inicio", "vigencia_fim"])
    ct["ini"], ct["fim"], ct["v"] = _dt(ct["vigencia_inicio"]), _dt(ct["vigencia_fim"]), _reais(ct["valor"])
    ct = ct[(ct["v"] > 0) & ct["ini"].notna() & ct["fim"].notna() & (ct["fim"] > ct["ini"])]

    datas = [u["fechamento_dt"].max(), u["abertura_dt"].max(), pd.to_datetime(abertas["lido_em"], errors="coerce").max()]
    corte = max(x for x in datas if pd.notna(x)).normalize() + pd.Timedelta(days=1)  # exclusivo
    frota = (equip[(equip["inativo"].fillna("") != "SIM") & ~equip["tag"].isin(coletivas)]
             .assign(modelo=lambda e: (e["descricao"] + " - " + e["modelo"] + " (" + e["fabricante"] + ")")
                     .map(_chave_modelo))[["tag", "modelo", "setor"]])
    return {"os": u, "causas": causas, "pend": pend, "contratos": ct, "equip": equip, "corte": corte,
            "modelos_ativos": frota.groupby("modelo").size(), "frota": frota, "defeitos": defeitos,
            "custos_suspeitos": suspeitos, "coletivas": coletivas}


# ---------- cálculo ----------

def janela(ref: str, corte: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp, bool]:
    ini = pd.Timestamp(f"{ref}-01")
    prox = ini + pd.offsets.MonthBegin(1)
    return ini, min(prox, corte), corte < prox


def _no(s: pd.Series, ini, fim) -> pd.Series:
    return (s >= ini) & (s < fim)


def _razao(n, d):
    return float(n) / float(d) if d else None


def _ttr_dias(os_: pd.DataFrame) -> pd.Series:
    """Tempo de restabelecimento em dias: parada -> retorno quando os dois estão preenchidos e coerentes;
    senão abertura -> fechamento da OS."""
    real = os_["parada_dt"].notna() & os_["funcionamento_dt"].notna() & (os_["funcionamento_dt"] >= os_["parada_dt"])
    ini = os_["parada_dt"].where(real, os_["abertura_dt"])
    fim = os_["funcionamento_dt"].where(real, os_["fechamento_dt"])
    return ((fim - ini).dt.total_seconds() / 86400).clip(lower=0)


def _uniao_horas(intervalos: pd.DataFrame) -> float:
    """Soma das horas de parada por equipamento, sem contar duas vezes OS que se sobrepõem."""
    total = 0.0
    for _, g in intervalos.sort_values("ini").groupby("tag"):
        fim_atual = None
        for ini, fim in zip(g["ini"], g["fim"]):
            if fim_atual is None or ini > fim_atual:
                total += (fim - ini).total_seconds()
                fim_atual = fim
            elif fim > fim_atual:
                total += (fim - fim_atual).total_seconds()
                fim_atual = fim
    return total / 3600


def indicadores_mes(p: dict, ref: str, cfg: dict) -> pd.DataFrame:
    ini, fim, _ = janela(ref, p["corte"])
    u, linhas = p["os"], []

    def add(ind, valor, num=None, den=None, recorte="total"):
        linhas.append({"referencia": ref, "indicador": ind, "recorte": recorte,
                       "valor": None if valor is None or pd.isna(valor) else float(valor),
                       "numerador": None if num is None else float(num),
                       "denominador": None if den is None else float(den)})

    cor, prev = u[u["tipo"] == "CORRETIVA"], u[u["tipo"] == "PREVENTIVA"]
    for nome, g in (("corretivas", cor), ("preventivas", prev)):
        add(f"{nome}_abertas", _no(g["abertura_dt"], ini, fim).sum())
        add(f"{nome}_fechadas", _no(g["fechamento_dt"], ini, fim).sum())
        add(f"backlog_{nome}", ((g["abertura_dt"] < fim) & ~(g["fechamento_dt"] < fim)).sum())

    venc = prev["abertura_dt"] + pd.Timedelta(days=cfg["preventiva_tolerancia_dias"])
    vencem = _no(venc, ini, fim)
    cumpridas = vencem & (prev["fechamento_dt"] <= venc)
    add("cumprimento_preventivas", _razao(cumpridas.sum(), vencem.sum()), cumpridas.sum(), vencem.sum())
    # o mesmo em 3 meses: a abertura das preventivas em lote faz o valor de um mês só oscilar muito
    vencem3 = _no(venc, ini - pd.DateOffset(months=2), fim)
    cumpridas3 = vencem3 & (prev["fechamento_dt"] <= venc)
    add("cumprimento_preventivas_3m", _razao(cumpridas3.sum(), vencem3.sum()), cumpridas3.sum(), vencem3.sum())
    fc_n, fp_n = _no(cor["fechamento_dt"], ini, fim).sum(), _no(prev["fechamento_dt"], ini, fim).sum()
    add("pct_corretivas", _razao(fc_n, fc_n + fp_n), fc_n, fc_n + fp_n)
    # fluxo e carga: todas as OS (qualquer tipo) abertas e fechadas no mês
    ab_n, fe_n = _no(u["abertura_dt"], ini, fim).sum(), _no(u["fechamento_dt"], ini, fim).sum()
    add("fluxo_os", _razao(fe_n, ab_n), fe_n, ab_n)
    fte = float(cfg.get("tecnicos_fte") or 0)
    add("os_por_tecnico", fe_n / fte if fte else None, fe_n, fte or None)

    if ini >= p["corte"] - pd.DateOffset(months=2):
        # o cadastro de planos só existe como está hoje: este indicador só vale para os meses recentes
        e = p["equip"]
        alvo = e[(e["inativo"].fillna("") != "SIM") & e["criticidade"].isin(["ALTA", "MEDIA"])]
        com = (alvo["tem_plano"].fillna("") == "SIM").sum()
        add("cobertura_plano", _razao(com, len(alvo)), com, len(alvo))
        if fte:
            add("equipamentos_por_tecnico", len(p["frota"]) / fte, len(p["frota"]), fte)

    # tempos das corretivas fechadas no mês (médias, NBR 5462). TTR = parada -> retorno quando os dois estão
    # preenchidos; senão abertura -> fechamento da OS
    fc = cor[_no(cor["fechamento_dt"], ini, fim)]
    ttr = _ttr_dias(fc)
    add("mttr_d", ttr.mean(), ttr.sum(), ttr.count())
    add("ttr_p90_d", ttr.quantile(0.9) if ttr.count() else None, None, ttr.count())
    for c, r in ttr.groupby(fc["criticidade"]):
        add("mttr_d", r.mean(), r.sum(), r.count(), recorte=c)
    prazos = cfg["prazo_restabelecimento_dias"]
    prazo = fc["criticidade"].map(lambda c: prazos.get(c, prazos.get("SEM"))).astype(float)
    no_prazo = int((ttr <= prazo).sum())
    add("mantenabilidade", _razao(no_prazo, ttr.count()), no_prazo, ttr.count())
    resp = ((fc["primeira_acao_dt"] - fc["abertura_dt"]).dt.total_seconds() / 3600).clip(lower=0).dropna()
    add("tempo_resposta_h", resp.mean() if len(resp) else None, resp.sum(), len(resp))

    pend = p["pend"][_no(p["pend"]["fim"], ini, fim)]
    total_pend = pend["dias"].sum()
    add("pendencia_dias", total_pend, None, len(pend))
    for quem, dias in pend.groupby("quem")["dias"].sum().items():
        add("pendencia_dias", dias, None, None, recorte=quem)
    externo = pend.loc[pend["quem"] != "MEH", "dias"].sum()
    add("pct_pendencia_externa", _razao(externo, total_pend), externo, total_pend)

    ca = cor[_no(cor["abertura_dt"], ini, fim) & cor["tag_valida"]]
    add("reincidencia", _razao(ca["reincidente"].sum(), len(ca)), ca["reincidente"].sum(), len(ca))
    com_causa = fc[fc["tem_causa"]]
    add("pct_causa_uso", _razao(com_causa["causa_uso"].sum(), len(com_causa)), com_causa["causa_uso"].sum(),
        len(com_causa))

    # custos: das OS fechadas no mês, mais o rateio dos contratos vigentes
    fm = u[_no(u["fechamento_dt"], ini, fim)]
    pecas, ext, horas = fm["custo_peca"].sum(), fm["custo_servicoexterno"].sum(), fm["horas"].sum()
    mao = horas * float(cfg["custo_hora_tecnico"] or 0)
    ct = p["contratos"]
    sobrepoe = ((ct["fim"].clip(upper=fim) - ct["ini"].clip(lower=ini)).dt.total_seconds()).clip(lower=0)
    contratos = (ct["v"] * sobrepoe / (ct["fim"] - ct["ini"]).dt.total_seconds()).sum()
    add("custo_pecas", pecas)
    add("custo_servicos_externos", ext)
    add("horas_tecnicas", horas)
    add("custo_mao_de_obra", mao if cfg["custo_hora_tecnico"] else None)
    add("custo_contratos", contratos, None, int((sobrepoe > 0).sum()))
    add("custo_total", pecas + ext + mao + contratos)
    com_custo = int(((fm["custo_peca"] + fm["custo_servicoexterno"]) > 0).sum())
    add("custo_medio_os", (pecas + ext) / com_custo if com_custo else None, pecas + ext, com_custo)

    # disponibilidade estimada: tempo com corretiva aberta nos equipamentos críticos (pior caso), trocado pelo
    # intervalo parada -> retorno quando a OS tem os dois preenchidos
    e = p["equip"]
    criticos = set(e.loc[(e["inativo"].fillna("") != "SIM") & e["criticidade"].isin(
        [normalizar(c) for c in cfg["criticidades_disponibilidade"]]), "tag"]) - p["coletivas"]
    cc = cor[cor["tag"].isin(criticos) & cor["abertura_dt"].notna()].copy()
    real = cc["parada_dt"].notna() & cc["funcionamento_dt"].notna() & (cc["funcionamento_dt"] >= cc["parada_dt"])
    cc["ini"] = cc["parada_dt"].where(real, cc["abertura_dt"]).clip(lower=ini)
    cc["fim"] = cc["funcionamento_dt"].where(real, cc["fechamento_dt"].fillna(p["corte"])).clip(upper=fim)
    cc["real"] = real
    cc = cc[cc["fim"] > cc["ini"]]
    parado_h = _uniao_horas(cc[["tag", "ini", "fim"]])
    total_h = len(criticos) * (fim - ini).total_seconds() / 3600
    add("disponibilidade_estimada", 1 - parado_h / total_h if total_h else None, parado_h, total_h)
    add("downtime_h", parado_h, parado_h, len(criticos))
    add("disp_fonte_real", _razao(cc["real"].sum(), len(cc)), cc["real"].sum(), len(cc))

    n = len(fc)
    tem_parada = (fc["parada_dt"].notna() & fc["funcionamento_dt"].notna()).sum()
    tem_custo = ((fc["custo_peca"] + fc["custo_servicoexterno"]) > 0).sum()
    add("qual_parada", _razao(tem_parada, n), tem_parada, n)
    add("qual_causa", _razao(fc["tem_causa"].sum(), n), fc["tem_causa"].sum(), n)
    add("qual_custo", _razao(tem_custo, n), tem_custo, n)
    return pd.DataFrame(linhas)


def rankings_mes(p: dict, ref: str, cfg: dict) -> dict[str, pd.DataFrame]:
    ini, fim, _ = janela(ref, p["corte"])
    u, top = p["os"], int(cfg["ranking_tamanho"])
    r = {}
    fc = u[(u["tipo"] == "CORRETIVA") & _no(u["fechamento_dt"], ini, fim)]
    cs = p["causas"][p["causas"]["os"].isin(fc["os"])]["causa"].value_counts()
    r["causas"] = pd.DataFrame({"Causa": cs.index, "OS": cs.values,
                                "% das corretivas com causa": cs.values / max(fc["tem_causa"].sum(), 1)})

    pend = p["pend"][_no(p["pend"]["fim"], ini, fim)]
    r["motivos_pendencia"] = (pend.groupby(["motivo", "quem"])["dias"].agg(["count", "sum", "median"]).reset_index()
                              .sort_values("sum", ascending=False).head(top)
                              .rename(columns={"motivo": "Motivo", "quem": "Quem age", "count": "Pendências concluídas",
                                               "sum": "Dias (soma)", "median": "Dias (mediana)"}))
    return {k: v.reset_index(drop=True) for k, v in r.items()}


def meses_ate(ref: str, n: int) -> list[str]:
    fim = pd.Period(ref, "M")
    return [str(fim - i) for i in range(n - 1, -1, -1)]


def calcular(p: dict, refs: list[str], cfg: dict) -> tuple[pd.DataFrame, dict[str, dict[str, pd.DataFrame]]]:
    kpis = pd.concat([indicadores_mes(p, r, cfg) for r in refs], ignore_index=True)
    return kpis, {r: {**rankings_mes(p, r, cfg), **tabelas_equipamentos(p, r, cfg)} for r in refs}


# ---------- saída ----------

def formatar(valor, unidade: str) -> str:
    if valor is None or pd.isna(valor):
        return "—"
    if unidade == "pct":
        return f"{valor * 100:.1f}%".replace(".", ",")
    if unidade == "R$":
        return "R$ " + f"{valor:,.0f}".replace(",", ".")
    if unidade in ("dias", "horas"):
        return f"{valor:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".") + (" d" if unidade == "dias" else " h")
    if unidade == "n1":
        return f"{valor:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{valor:,.0f}".replace(",", ".")


# sentido de "melhor": sobe = bom (maior) ou sobe = ruim (menor); os demais só dizem se subiu ou caiu
MELHOR = {"cumprimento_preventivas": "maior", "cumprimento_preventivas_3m": "maior", "cobertura_plano": "maior",
          "disponibilidade_estimada": "maior", "disp_fonte_real": "maior", "qual_parada": "maior",
          "qual_causa": "maior", "qual_custo": "maior", "backlog_corretivas": "menor", "backlog_preventivas": "menor",
          "tempo_resposta_h": "menor", "mttr_d": "menor", "ttr_p90_d": "menor",
          "mantenabilidade": "maior", "fluxo_os": "maior", "downtime_h": "menor",
          "pendencia_dias": "menor", "pct_pendencia_externa": "menor", "reincidencia": "menor",
          "pct_causa_uso": "menor", "pct_corretivas": "menor"}
NA_MEDIA = 0.02     # diferença relativa abaixo disso conta como "igual"
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def mes_curto(ref: str) -> str:
    return f"{MESES[int(ref[5:]) - 1]}/{ref[2:4]}"


def comparar(ind: str, v, base) -> str:
    """melhor | pior | igual | subiu | caiu | '' (sem base)."""
    if v is None or base is None or pd.isna(v) or pd.isna(base):
        return ""
    d = v - base
    if abs(d) <= NA_MEDIA * max(abs(base), 1e-9):
        return "igual"
    sentido = MELHOR.get(ind)
    if not sentido:
        return "subiu" if d > 0 else "caiu"
    return "melhor" if (d > 0) == (sentido == "maior") else "pior"


def media_anterior(serie: pd.Series, ref: str, n: int = 12):
    antes = serie[serie.index < ref].dropna().tail(n)
    return antes.mean() if len(antes) >= 3 else None


def principais(cfg: dict) -> list[str]:
    return [i for i in (cfg.get("painel") or {}).get("principais") or [] if i in INDICADORES]


def situacao(ind: str, valor, cfg: dict) -> str:
    meta = cfg["metas"].get(ind)
    if not meta or valor is None or pd.isna(valor):
        return ""
    ok = valor >= meta["valor"] if meta["sentido"] == "maior" else valor <= meta["valor"]
    return "Dentro da meta" if ok else "Fora da meta"


def resumo(kpis: pd.DataFrame, ref: str, cfg: dict) -> pd.DataFrame:
    tot = kpis[kpis["recorte"] == "total"].pivot(index="indicador", columns="referencia", values="valor")
    meses = sorted(tot.columns)
    anterior = meses[meses.index(ref) - 1] if meses.index(ref) else None
    ult12 = [m for m in meses if m <= ref][-12:]
    linhas = []
    for ind, (secao, nome, un) in INDICADORES.items():
        if ind not in tot.index:
            continue
        v = tot.at[ind, ref]
        va = tot.at[ind, anterior] if anterior else None
        meta = cfg["metas"].get(ind)
        linhas.append({"Seção": secao, "Indicador": nome, "id": ind, "unidade": un, "valor": v, "anterior": va,
                       "Mês": formatar(v, un), "Mês anterior": formatar(va, un),
                       "Média 12 meses": formatar(tot.loc[ind, ult12].mean(), un),
                       "Meta": (("≥ " if meta["sentido"] == "maior" else "≤ ") + formatar(meta["valor"], un)) if meta else "",
                       "Situação": situacao(ind, v, cfg)})
    return pd.DataFrame(linhas)


DEFINICOES = [
    ("Corretivas/preventivas abertas e fechadas", "OS do tipo, pela data de abertura ou de fechamento no mês."),
    ("Em aberto no fim do mês (backlog)", "OS abertas até o fim do mês e não fechadas até lá. Reconstruído pelas datas; "
                                          "OS canceladas ou excluídas do Effort não entram."),
    ("Cumprimento das preventivas no prazo", "Preventivas com vencimento no período (abertura + tolerância de "
                                             "indicadores.yaml) concluídas até o vencimento ÷ preventivas com "
                                             "vencimento no período. A versão de 3 meses soma o mês e os 2 anteriores."),
    ("Índice de corretivas", "Corretivas fechadas ÷ (corretivas + preventivas fechadas) no mês."),
    ("Fluxo de OS", "OS fechadas ÷ OS abertas no mês, todos os tipos. Acima de 100% o estoque de OS diminui."),
    ("OS fechadas por técnico", "OS fechadas no mês ÷ técnicos FTE (tecnicos_fte em indicadores.yaml)."),
    ("Equipamentos por técnico", "Equipamentos ativos com TAG própria ÷ técnicos FTE. Cadastro atual."),
    ("TTR (tempo de restabelecimento)", "Parada → retorno ao funcionamento quando os dois estão preenchidos na OS; senão "
                                        "abertura → fechamento da OS. Corretivas fechadas no mês."),
    ("MTTR", "Média dos TTR (NBR 5462: tempo médio de restabelecimento). Inclui esperas por peça e fornecedor."),
    ("Restabelecimento: 90% em até", "Percentil 90 dos TTR do mês: mostra a dispersão que a média esconde."),
    ("Mantenabilidade", "Corretivas com TTR dentro do prazo da criticidade (prazo_restabelecimento_dias em "
                        "indicadores.yaml) ÷ corretivas fechadas no mês."),
    ("Tempo médio de resposta", "Média, nas corretivas fechadas no mês, da abertura até o primeiro serviço lançado."),
    ("Dias parados em pendência", "Pendências concluídas no mês; quem age vem de regras.yaml."),
    ("Reincidência", "Corretivas abertas até N dias (indicadores.yaml) depois de fechar outra corretiva no mesmo "
                     "equipamento ÷ corretivas abertas no mês. Não exige o mesmo defeito."),
    ("Falhas", "Corretivas menos as de causa ou defeito da lista nao_falha de indicadores.yaml (erro de uso, fatores "
               "externos, acompanhamento, rotina, calibração, instalação, atualização, dúvidas)."),
    ("Custos", "Peças e serviços externos com valor lançado nas OS fechadas no mês; contratos rateados pelos dias de "
               "vigência; mão de obra só com custo-hora configurado."),
    ("Custo médio por OS", "Peças + serviços externos ÷ OS fechadas no mês com algum custo lançado."),
    ("Disponibilidade dos críticos", "1 − horas paradas ÷ horas do mês, nos equipamentos ativos das criticidades "
                                     "configuradas. Parado = TTR de cada corretiva, sem contar duas vezes OS sobrepostas."),
    ("Downtime dos críticos", "Soma das horas paradas usadas na disponibilidade."),
    ("MOTBF (dias)", "Tempo de operação entre falhas: (dias da janela − dias parado) ÷ falhas. Por modelo e no parque, "
                     "soma das unidades ativas. Janela de 12 meses até o fim do mês."),
    ("MTTR por equipamento", "Média dos TTR das corretivas fechadas na janela de 12 meses."),
    ("Disponibilidade por equipamento", "1 − dias parado ÷ dias da janela, sem contar duas vezes OS sobrepostas."),
    ("Confiabilidade", "Equipamentos ativos sem falha na janela de 12 meses ÷ equipamentos ativos (por modelo e no "
                       "parque)."),
    ("Falhas por unidade/ano", "Falhas ÷ unidades ativas ÷ anos da janela."),
    ("Custo de manutenção por equipamento", "Peças e serviços externos lançados nas OS. O que o contrato cobre não "
                                            "aparece."),
]


def exportar_excel(arquivo: Path, kpis: pd.DataFrame, rankings: dict, ref: str, cfg: dict, corte: pd.Timestamp):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    arquivo.parent.mkdir(parents=True, exist_ok=True)
    res = resumo(kpis, ref, cfg)
    tot = kpis[kpis["recorte"] == "total"]
    serie = tot.pivot(index="indicador", columns="referencia", values="valor")
    serie = serie.loc[[i for i in INDICADORES if i in serie.index]]
    serie.insert(0, "Unidade", [INDICADORES[i][2] for i in serie.index])
    serie.insert(0, "Indicador", [INDICADORES[i][1] for i in serie.index])
    serie.insert(0, "Seção", [INDICADORES[i][0] for i in serie.index])
    recortes = kpis[kpis["recorte"] != "total"].pivot_table(index=["indicador", "recorte"], columns="referencia",
                                                            values="valor").reset_index()

    with pd.ExcelWriter(arquivo, engine="openpyxl") as w:
        capa = pd.DataFrame({"": [f"Relatório gerencial da Engenharia Clínica — {ref}",
                                  "VERSÃO DE TESTE: números para validação, não divulgar como oficiais.",
                                  f"Dados do Effort até {(corte - pd.Timedelta(days=1)):%d/%m/%Y}."]})
        capa.to_excel(w, sheet_name="Resumo", index=False, header=False)
        res.drop(columns=["id", "unidade", "valor", "anterior"]).to_excel(w, sheet_name="Resumo", index=False, startrow=4)
        serie.reset_index(drop=True).to_excel(w, sheet_name="Série mensal", index=False)
        recortes.to_excel(w, sheet_name="Recortes", index=False)
        for k, nome in RANKINGS.items():
            rankings[ref][k].to_excel(w, sheet_name=nome[:31], index=False)
        eqs = rankings[ref].get("eq_equipamentos")
        if eqs is not None and len(eqs):
            para_leitura(eqs).to_excel(w, sheet_name="Equipamentos", index=False)
            para_leitura(rankings[ref]["eq_modelos"]).to_excel(w, sheet_name="Modelos", index=False)
        pd.DataFrame(DEFINICOES, columns=["Indicador", "Como é calculado"]).to_excel(w, sheet_name="Definições", index=False)

        cab = PatternFill("solid", fgColor="E8EDF5")
        for ws in w.book.worksheets:
            linha_cab = 5 if ws.title == "Resumo" else 1
            for c in ws[linha_cab]:
                c.font, c.fill = Font(bold=True), cab
            for col in ws.columns:
                largura = max(len(str(c.value or "")) for c in col[linha_cab - 1:])
                ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(10, largura + 2), 70)
            ws.freeze_panes = ws.cell(row=linha_cab + 1, column=1)
        r = w.book["Resumo"]
        r["A1"].font, r["A2"].font = Font(bold=True, size=14), Font(bold=True, color="B4471F")
        for row in r.iter_rows(min_row=6):
            sit = row[-1]
            if sit.value == "Fora da meta":
                sit.font = Font(bold=True, color="B4471F")
            elif sit.value == "Dentro da meta":
                sit.font = Font(color="3F7A2B")
        for nome in ("Série mensal", "Recortes"):
            ws = w.book[nome]
            for row in ws.iter_rows(min_row=2):
                un = row[2].value if nome == "Série mensal" else INDICADORES.get(row[0].value, ("", "", "n"))[2]
                fmt = {"pct": "0.0%", "R$": '"R$" #,##0', "dias": "0.0", "horas": "0.0", "n1": "0.0"}.get(un, "#,##0")
                for c in row[3 if nome == "Série mensal" else 2:]:
                    c.number_format, c.alignment = fmt, Alignment(horizontal="right")


def salvar(banco_teste: Path, kpis: pd.DataFrame, rankings: dict, corte: pd.Timestamp, ref: str):
    con = sqlite3.connect(banco_teste)
    try:
        con.executescript(ESQUEMA_TESTE)
        kpis.to_sql("kpi_mensal", con, if_exists="append", index=False)
        con.executemany("INSERT INTO kpi_ranking VALUES (?,?,?)",
                        [(r, k, df.to_json(orient="records", force_ascii=False)) for r, rk in rankings.items()
                         for k, df in rk.items()])
        con.execute("INSERT INTO kpi_execucao VALUES (?,?,?,?)",
                    (dt.datetime.now().isoformat(timespec="seconds"), (corte - pd.Timedelta(days=1)).date().isoformat(),
                     ref, json.dumps(sorted(rankings))))
        con.commit()
    finally:
        con.close()


def copiar_banco(origem: Path, destino: Path):
    """Cópia consistente do banco de produção, aberto só para leitura."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{origem}?mode=ro", uri=True)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def executar(origem: Path, destino: Path, pasta: Path, meses: int, ref: str | None, cfg_path: Path,
             regras_path: Path) -> dict:
    if destino.resolve() == origem.resolve():
        raise SystemExit("O banco de teste não pode ser o banco de produção.")
    cfg, regras = carregar_cfg(cfg_path), Regras.carregar(regras_path)
    copiar_banco(origem, destino)
    p = preparar(ler_banco(destino), regras, cfg)
    ultimo = (p["corte"] - pd.Timedelta(days=1)).strftime("%Y-%m")
    completo = (p["corte"] - pd.offsets.MonthBegin(1) - pd.Timedelta(days=1)).strftime("%Y-%m") \
        if janela(ultimo, p["corte"])[2] else ultimo
    ref = ref or completo
    refs = sorted(set(meses_ate(ultimo, meses)) | {ref})
    kpis, rankings = calcular(p, refs, cfg)
    salvar(destino, kpis, rankings, p["corte"], ref)
    xlsx = pasta / f"relatorio_gerencial_{ref}.xlsx"
    exportar_excel(xlsx, kpis, rankings, ref, cfg, p["corte"])
    return {"ref": ref, "refs": refs, "corte": p["corte"], "kpis": kpis, "rankings": rankings, "excel": xlsx,
            "cfg": cfg}


def main():
    ap = argparse.ArgumentParser(description="Indicadores gerenciais mensais (versão de teste).")
    ap.add_argument("--teste", action="store_true", help="obrigatório enquanto a funcionalidade está em teste")
    ap.add_argument("--meses", type=int, default=24,
                    help="quantos meses calcular (padrão 24: a comparação com a média usa os 12 anteriores)")
    ap.add_argument("--ref", help="mês do relatório, AAAA-MM (padrão: último mês completo)")
    ap.add_argument("--origem", type=Path, default=config.BANCO, help="banco de produção (lido, nunca alterado)")
    a = ap.parse_args()
    if not a.teste:
        raise SystemExit("Os indicadores ainda estão em teste: rode com --teste. Nada foi feito.")
    r = executar(a.origem, config.BANCO_TESTE, config.BANCO_TESTE.parent, a.meses, a.ref, config.INDICADORES,
                 config.REGRAS)
    res = resumo(r["kpis"], r["ref"], r["cfg"])
    print(f"Dados até {(r['corte'] - pd.Timedelta(days=1)):%d/%m/%Y}; {len(r['refs'])} meses calculados "
          f"({r['refs'][0]} a {r['refs'][-1]}).\nRelatório de {r['ref']}:\n")
    for secao, g in res.groupby("Seção", sort=False):
        print(f"  {secao}")
        for _, l in g.iterrows():
            print(f"    {l['Indicador']:<58} {l['Mês']:>12}   (ant. {l['Mês anterior']:>10})  {l['Situação']}")
    print(f"\nBanco de teste: {config.BANCO_TESTE}\nExcel: {r['excel']}")


if __name__ == "__main__":
    main()

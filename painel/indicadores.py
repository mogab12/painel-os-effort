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
from .regras import Regras, normalizar

PADRAO = {
    "metas": {}, "preventiva_tolerancia_dias": 30, "reincidencia_dias": 30, "custo_hora_tecnico": 0,
    "criticidades_disponibilidade": ["ALTA"], "causas_de_uso": ["ERRO OPERACIONAL", "FALHA HUMANA"],
    "tags_coletivas": {"termos": ["DIVERSOS", "GENERICO"], "min_setores": 5, "incluir": []},
    "janela_ranking_meses": 12, "ranking_tamanho": 15, "modelo_min_equipamentos": 3,
    "substituicao_pesos": {"corretivas": 0.4, "custo": 0.3, "reincidencias": 0.2, "criticidade": 0.1},
}

# id: (seção, nome, unidade)
INDICADORES = {
    "corretivas_abertas": ("Execução", "Corretivas abertas", "n"),
    "corretivas_fechadas": ("Execução", "Corretivas fechadas", "n"),
    "backlog_corretivas": ("Execução", "Corretivas em aberto no fim do mês", "n"),
    "preventivas_abertas": ("Execução", "Preventivas abertas", "n"),
    "preventivas_fechadas": ("Execução", "Preventivas fechadas", "n"),
    "backlog_preventivas": ("Execução", "Preventivas em aberto no fim do mês", "n"),
    "cumprimento_preventivas": ("Execução", "Preventivas cumpridas no prazo", "pct"),
    "pct_corretivas": ("Execução", "Corretivas entre as OS fechadas (corretiva + preventiva)", "pct"),
    "cobertura_plano": ("Execução", "Equip. de criticidade alta/média com plano (cadastro atual)", "pct"),
    "tempo_primeiro_atendimento_h": ("Tempo", "Até o 1º serviço lançado (mediana)", "horas"),
    "tempo_reparo_mediana_d": ("Tempo", "Tempo de reparo da corretiva (mediana)", "dias"),
    "tempo_reparo_p90_d": ("Tempo", "Tempo de reparo: 90% fecham em até", "dias"),
    "pendencia_dias": ("Tempo", "Dias parados em pendência", "dias"),
    "pct_pendencia_externa": ("Tempo", "Tempo em pendência que depende de fora da MEH", "pct"),
    "reincidencia": ("Falhas", "Corretivas reincidentes", "pct"),
    "pct_causa_uso": ("Falhas", "Corretivas por erro de uso", "pct"),
    "custo_pecas": ("Custos", "Peças", "R$"),
    "custo_servicos_externos": ("Custos", "Serviços externos lançados na OS", "R$"),
    "horas_tecnicas": ("Custos", "Horas de técnicos lançadas", "horas"),
    "custo_mao_de_obra": ("Custos", "Mão de obra (horas x custo-hora)", "R$"),
    "custo_contratos": ("Custos", "Contratos (rateio da vigência)", "R$"),
    "custo_total": ("Custos", "Custo total", "R$"),
    "disponibilidade_estimada": ("Disponibilidade", "Disponibilidade estimada dos críticos", "pct"),
    "disp_fonte_real": ("Disponibilidade", "Paradas medidas pelo registro de parada/retorno", "pct"),
    "qual_parada": ("Qualidade do dado", "Corretivas com parada e retorno preenchidos", "pct"),
    "qual_causa": ("Qualidade do dado", "Corretivas com causa registrada", "pct"),
    "qual_custo": ("Qualidade do dado", "Corretivas com algum custo lançado", "pct"),
}
SECOES = ["Execução", "Tempo", "Falhas", "Custos", "Disponibilidade", "Qualidade do dado"]
RANKINGS = {"top_equipamentos": "Equipamentos com mais corretivas", "top_modelos": "Modelos com mais falhas",
            "causas": "Causas das corretivas", "motivos_pendencia": "Onde as OS ficam paradas",
            "substituicao": "Candidatos à substituição"}
ACOES = ("servico", "ocorrenciaservico")   # as ocorrências "solucionada" e simples levam a data da abertura (defeito relatado)
OCORRENCIAS = ("ocorrenciaservico", "ocorrenciasolucionada", "ocorrencia")
PESO_CRITICIDADE = {"ALTA": 1.0, "MEDIA": 0.5, "BAIXA": 0.0}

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

def carregar_cfg(caminho: str | Path) -> dict:
    p = Path(caminho)
    cfg = (yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None) or {}
    return {**PADRAO, **cfg}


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
        return {
            "fech": q("SELECT os, tag, equipamento, setor, tipo, abertura, fechamento FROM hist_os_fechadas"),
            "abertas": q("SELECT os, tag, equipamento, setor, tipo, abertura, lido_em FROM os_abertas"),
            "det": q("SELECT os, abertura, fechamento, parada, funcionamento FROM os_detalhe"),
            "ativ": q("SELECT os, tipo, data, descricao, fechada_em, causa, quantidade, valor_total FROM os_atividades"
                      " WHERE tipo IN ('servico','servicoexterno','peca','pendenciaconcluida','pendencia',"
                      "'ocorrenciaservico','ocorrenciasolucionada','ocorrencia')"),
            "equip": q("SELECT tag, descricao, modelo, fabricante, setor, criticidade, tem_plano, inativo"
                       " FROM hist_equipamentos WHERE ate IS NULL"),
            "contratos": q("SELECT numero, fornecedor, vigencia_inicio, vigencia_fim, valor FROM hist_contratos"),
        }
    finally:
        con.close()


def preparar(brutos: dict[str, pd.DataFrame], regras: Regras, cfg: dict) -> dict:
    """Monta as tabelas já tipadas que os indicadores usam. Tudo o que não depende do mês é feito aqui, uma vez."""
    fech, abertas, det, ativ = brutos["fech"], brutos["abertas"], brutos["det"], brutos["ativ"]
    equip = brutos["equip"].copy()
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
    horas = ativ[ativ["tipo"] == "servico"].assign(h=lambda x: _horas(x["quantidade"])).groupby("os")["h"].sum()
    u["horas"] = u["os"].map(horas).fillna(0.0)
    causas = ativ[ativ["tipo"].isin(OCORRENCIAS) & (ativ["causa"].fillna("") != "")]
    causas = causas.assign(causa=causas["causa"].str.strip().str.upper())[["os", "causa"]].drop_duplicates()
    u["tem_causa"] = u["os"].isin(causas["os"])
    uso = {normalizar(c) for c in cfg["causas_de_uso"]}
    u["causa_uso"] = u["os"].isin(causas.loc[causas["causa"].map(normalizar).isin(uso), "os"])

    # reincidência: corretiva aberta até N dias depois de fechar outra corretiva no mesmo equipamento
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
    modelos_ativos = (equip[equip["inativo"].fillna("") != "SIM"]
                      .assign(modelo=lambda e: (e["descricao"] + " - " + e["modelo"] + " (" + e["fabricante"] + ")")
                              .map(_chave_modelo)).groupby("modelo").size())
    return {"os": u, "causas": causas, "pend": pend, "contratos": ct, "equip": equip, "corte": corte,
            "modelos_ativos": modelos_ativos,
            "coletivas": coletivas}


# ---------- cálculo ----------

def janela(ref: str, corte: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp, bool]:
    ini = pd.Timestamp(f"{ref}-01")
    prox = ini + pd.offsets.MonthBegin(1)
    return ini, min(prox, corte), corte < prox


def _no(s: pd.Series, ini, fim) -> pd.Series:
    return (s >= ini) & (s < fim)


def _razao(n, d):
    return float(n) / float(d) if d else None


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
    fc_n, fp_n = _no(cor["fechamento_dt"], ini, fim).sum(), _no(prev["fechamento_dt"], ini, fim).sum()
    add("pct_corretivas", _razao(fc_n, fc_n + fp_n), fc_n, fc_n + fp_n)

    if ini >= p["corte"] - pd.DateOffset(months=2):
        # o cadastro de planos só existe como está hoje: este indicador só vale para os meses recentes
        e = p["equip"]
        alvo = e[(e["inativo"].fillna("") != "SIM") & e["criticidade"].isin(["ALTA", "MEDIA"])]
        com = (alvo["tem_plano"].fillna("") == "SIM").sum()
        add("cobertura_plano", _razao(com, len(alvo)), com, len(alvo))

    # tempos das corretivas fechadas no mês
    fc = cor[_no(cor["fechamento_dt"], ini, fim)]
    reparo = ((fc["fechamento_dt"] - fc["abertura_dt"]).dt.total_seconds() / 86400).clip(lower=0)
    add("tempo_reparo_mediana_d", reparo.median(), None, reparo.count())
    add("tempo_reparo_p90_d", reparo.quantile(0.9) if reparo.count() else None, None, reparo.count())
    for c, r in reparo.groupby(fc["criticidade"]):
        add("tempo_reparo_mediana_d", r.median(), None, r.count(), recorte=c)
    atend = ((fc["primeira_acao_dt"] - fc["abertura_dt"]).dt.total_seconds() / 3600).clip(lower=0).dropna()
    add("tempo_primeiro_atendimento_h", atend.median() if len(atend) else None, None, len(atend))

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
    jan_ini = ini - pd.DateOffset(months=int(cfg["janela_ranking_meses"]) - 1)
    u, top = p["os"], int(cfg["ranking_tamanho"])
    cor = u[(u["tipo"] == "CORRETIVA") & _no(u["abertura_dt"], jan_ini, fim)]
    por_tag = (cor[cor["tag_valida"]].assign(custo=lambda x: x["custo_peca"] + x["custo_servicoexterno"])
               .groupby("tag").agg(equipamento=("equipamento", "last"), setor=("setor", "last"),
                                   criticidade=("criticidade", "last"), corretivas=("os", "count"),
                                   reincidencias=("reincidente", "sum"), custo=("custo", "sum"),
                                   ultima=("abertura_dt", "max")).reset_index())
    r = {}
    r["top_equipamentos"] = (por_tag.sort_values(["corretivas", "custo"], ascending=False).head(top)
                             .assign(ultima=lambda x: x["ultima"].dt.strftime("%d/%m/%Y"))
                             .rename(columns={"tag": "TAG", "equipamento": "Equipamento", "setor": "Setor",
                                              "criticidade": "Criticidade", "corretivas": "Corretivas",
                                              "reincidencias": "Reincidências", "custo": "Custo (R$)",
                                              "ultima": "Última corretiva"}))

    meses = (fim - jan_ini).days / 365.25
    mod = cor[cor["tag_valida"]].groupby("modelo").agg(corretivas=("os", "count"),
                                                       equipamentos_com_falha=("tag", "nunique")).reset_index()
    mod["ativos"] = mod["modelo"].map(p["modelos_ativos"]).fillna(0).astype(int)
    mod = mod[mod["ativos"] >= int(cfg["modelo_min_equipamentos"])]
    mod["por_equip_ano"] = mod["corretivas"] / mod["ativos"] / meses
    mod["mtbf_dias"] = mod["ativos"] * meses * 365.25 / mod["corretivas"]
    r["top_modelos"] = (mod.sort_values("por_equip_ano", ascending=False).head(top)
                        .rename(columns={"modelo": "Modelo", "corretivas": "Corretivas",
                                         "equipamentos_com_falha": "Equipamentos com falha",
                                         "ativos": "Equipamentos ativos", "por_equip_ano": "Corretivas por equip./ano",
                                         "mtbf_dias": "MTBF (dias)"}))

    fc = u[(u["tipo"] == "CORRETIVA") & _no(u["fechamento_dt"], ini, fim)]
    cs = p["causas"][p["causas"]["os"].isin(fc["os"])]["causa"].value_counts()
    r["causas"] = pd.DataFrame({"Causa": cs.index, "OS": cs.values,
                                "% das corretivas com causa": cs.values / max(fc["tem_causa"].sum(), 1)})

    pend = p["pend"][_no(p["pend"]["fim"], ini, fim)]
    r["motivos_pendencia"] = (pend.groupby(["motivo", "quem"])["dias"].agg(["count", "sum", "median"]).reset_index()
                              .sort_values("sum", ascending=False).head(top)
                              .rename(columns={"motivo": "Motivo", "quem": "Quem age", "count": "Pendências concluídas",
                                               "sum": "Dias (soma)", "median": "Dias (mediana)"}))

    s = por_tag.copy()
    pesos = cfg["substituicao_pesos"]
    if not s.empty:
        s["pontuacao"] = (pesos["corretivas"] * s["corretivas"].rank(pct=True)
                          + pesos["custo"] * s["custo"].rank(pct=True)
                          + pesos["reincidencias"] * s["reincidencias"].rank(pct=True)
                          + pesos["criticidade"] * s["criticidade"].map(PESO_CRITICIDADE).fillna(0))
        s = s[s["corretivas"] >= 3].sort_values("pontuacao", ascending=False).head(top)

        def porque(l):
            t = [f"{l['corretivas']} corretivas em {cfg['janela_ranking_meses']} meses"]
            if l["reincidencias"]:
                t.append(f"{int(l['reincidencias'])} reincidência{'s' if l['reincidencias'] > 1 else ''}")
            if l["custo"] > 0:
                t.append(f"R$ {l['custo']:,.0f} em peças/serviços".replace(",", "."))
            if l["criticidade"] == "ALTA":
                t.append("criticidade alta")
            return "; ".join(t)
        s["porque"] = s.apply(porque, axis=1) if len(s) else ""
    r["substituicao"] = s.reindex(columns=["tag", "equipamento", "setor", "criticidade", "pontuacao", "porque"]).rename(
        columns={"tag": "TAG", "equipamento": "Equipamento", "setor": "Setor", "criticidade": "Criticidade",
                 "pontuacao": "Pontuação", "porque": "Por quê"})
    return {k: v.reset_index(drop=True) for k, v in r.items()}


def meses_ate(ref: str, n: int) -> list[str]:
    fim = pd.Period(ref, "M")
    return [str(fim - i) for i in range(n - 1, -1, -1)]


def calcular(p: dict, refs: list[str], cfg: dict) -> tuple[pd.DataFrame, dict[str, dict[str, pd.DataFrame]]]:
    kpis = pd.concat([indicadores_mes(p, r, cfg) for r in refs], ignore_index=True)
    return kpis, {r: rankings_mes(p, r, cfg) for r in refs}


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
    return f"{valor:,.0f}".replace(",", ".")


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
    ("Em aberto no fim do mês", "OS abertas até o fim do mês e não fechadas até lá. Reconstruído pelas datas; OS "
                                "canceladas ou excluídas do Effort não entram."),
    ("Preventivas cumpridas no prazo", "Preventivas cujo prazo (abertura + tolerância de indicadores.yaml) vence no "
                                       "mês; cumprida se fechada até o prazo."),
    ("Até o 1º atendimento", "Da abertura da OS até o primeiro lançamento (serviço, ocorrência ou pendência). "
                             "Corretivas fechadas no mês."),
    ("Tempo de reparo", "Da abertura ao fechamento das corretivas fechadas no mês (inclui tempo parado em pendência)."),
    ("Dias parados em pendência", "Pendências concluídas no mês; quem age vem de regras.yaml."),
    ("Reincidência", "Corretiva aberta até N dias depois de fechar outra corretiva no mesmo equipamento."),
    ("Custos", "Peças e serviços externos com valor lançado nas OS fechadas no mês; contratos rateados pelos dias de "
               "vigência; mão de obra só com custo-hora configurado."),
    ("Disponibilidade estimada", "1 − horas paradas / horas do mês, nos equipamentos ativos de criticidade "
                                 "configurada. Parado = intervalo parada→retorno quando preenchido; senão, todo o "
                                 "tempo com corretiva aberta (pior caso)."),
    ("MTBF (dias)", "Equipamentos ativos do modelo × período ÷ corretivas no período."),
    ("Candidatos à substituição", "Percentil de corretivas, custo e reincidências nos últimos meses, mais o peso "
                                  "da criticidade (pesos em indicadores.yaml). Exige pelo menos 3 corretivas."),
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
                fmt = {"pct": "0.0%", "R$": '"R$" #,##0', "dias": "0.0", "horas": "0.0"}.get(un, "#,##0")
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

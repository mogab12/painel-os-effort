"""Indicadores por equipamento e por modelo — VERSÃO DE TESTE (roda junto com painel/indicadores.py).

Nos últimos N meses (padrão 12) até o fim do mês do relatório, para cada equipamento com TAG própria:
corretivas (e as da janela anterior), falhas, MOTBF, MTTR, downtime, disponibilidade, reincidência e custo de
manutenção. Por modelo e no parque: falhas por unidade/ano, confiabilidade, MOTBF e MTTR. Só descreve os dados.

Definições (NBR 5462 e a convenção da aula de indicadores):
- TTR de uma corretiva: parada -> retorno quando preenchidos; senão abertura -> fechamento da OS;
  OS que se sobrepõem no mesmo equipamento não contam duas vezes no downtime;
- falha: corretiva sem causa/defeito da lista nao_falha (erro de uso, fatores externos, acompanhamento...);
- MTTR: média dos TTR das corretivas fechadas na janela;
- MOTBF: tempo de operação (dias da janela - dias parado) / falhas;
- disponibilidade: 1 - dias parado / dias da janela;
- confiabilidade: unidades ativas sem falha na janela / unidades ativas;
- reincidência: corretivas abertas até N dias (indicadores.yaml) depois de fechar outra no mesmo equipamento;
- custo de manutenção: peças e serviços externos lançados nas OS (o que o contrato cobre não aparece)."""
from __future__ import annotations

import pandas as pd

PADRAO = {"janela_meses": 12, "grafico_tamanho": 15, "modelo_min_unidades": 3}

COLUNAS = ["tag", "equipamento", "modelo", "setor", "criticidade", "corretivas", "anteriores", "falhas", "motbf_dias",
           "mttr_dias", "dias_parado", "disponibilidade", "reincidencia", "custo"]
ROTULOS = {"tag": "TAG", "equipamento": "Equipamento", "modelo": "Modelo", "setor": "Setor", "criticidade": "Criticidade",
           "corretivas": "Corretivas", "anteriores": "Corretivas (12 meses antes)", "falhas": "Falhas", "motbf_dias": "MOTBF (dias)",
           "mttr_dias": "MTTR (dias)", "dias_parado": "Downtime (dias)", "disponibilidade": "Disponibilidade", "reincidencia": "Reincidência",
           "custo": "Custo de manutenção (R$)", "unidades": "Unidades ativas",
           "unidades_com_falha": "Unidades com falha", "falhas_unidade_ano": "Falhas por unidade/ano",
           "confiabilidade": "Confiabilidade"}


def _intervalos(cor: pd.DataFrame, corte) -> pd.DataFrame:
    real = cor["parada_dt"].notna() & cor["funcionamento_dt"].notna() & (cor["funcionamento_dt"] >= cor["parada_dt"])
    return pd.DataFrame({"tag": cor["tag"], "a": cor["parada_dt"].where(real, cor["abertura_dt"]),
                         "b": cor["funcionamento_dt"].where(real, cor["fechamento_dt"].fillna(corte)),
                         "fechada": cor["fechamento_dt"].notna()}, index=cor.index)


def _dias_parado(g: pd.DataFrame, ini, fim) -> float:
    total, ate = 0.0, None
    for a, b in sorted(zip(g["a"], g["b"])):
        a, b = max(a, ini), min(b, fim)
        if b <= a:
            continue
        if ate is None or a > ate:
            total += (b - a).total_seconds()
            ate = b
        elif b > ate:
            total += (b - ate).total_seconds()
            ate = b
    return total / 86400


def analisar(p: dict, ref: str, cfg: dict) -> dict[str, pd.DataFrame]:
    c = cfg["equipamentos"]
    n = int(c["janela_meses"])
    ini_mes = pd.Timestamp(f"{ref}-01")
    fim = min(ini_mes + pd.offsets.MonthBegin(1), p["corte"])
    ini = ini_mes - pd.DateOffset(months=n - 1)
    ini_ant = ini - pd.DateOffset(months=n)
    dias = max((fim - ini).total_seconds() / 86400, 1)
    u = p["os"]
    cor = u[(u["tipo"] == "CORRETIVA") & u["tag_valida"] & u["abertura_dt"].notna()]
    jan = cor[(cor["abertura_dt"] >= ini) & (cor["abertura_dt"] < fim)]
    ant = cor[(cor["abertura_dt"] >= ini_ant) & (cor["abertura_dt"] < ini)]
    ativos = len(p["frota"])

    iv = _intervalos(cor, p["corte"])
    parado = pd.Series({t: _dias_parado(g, ini, fim) for t, g in iv[(iv["b"] > ini) & (iv["a"] < fim)].groupby("tag")},
                       dtype=float)
    # MTTR: corretivas fechadas na janela
    fech = iv[iv["fechada"] & (cor["fechamento_dt"] >= ini) & (cor["fechamento_dt"] < fim)]
    reparo = ((fech["b"] - fech["a"]).dt.total_seconds() / 86400).clip(lower=0)

    resumo = pd.DataFrame([{
        "inicio": ini.date().isoformat(), "fim": (fim - pd.Timedelta(days=1)).date().isoformat(), "meses": n,
        "corretivas": len(jan), "equipamentos_com_corretiva": jan["tag"].nunique(), "equipamentos_ativos": ativos,
        "falhas": int(jan["falha"].sum()),
        "confiabilidade": 1 - jan.loc[jan["falha"] & jan["tag"].isin(p["frota"]["tag"]), "tag"].nunique() / ativos
        if ativos else None,
        "downtime_dias": float(parado.sum()),
        "motbf_dias": (ativos * dias - parado.sum()) / jan["falha"].sum() if jan["falha"].sum() else None,
        "mttr_dias": reparo.mean() if len(reparo) else None,
        "reincidencia": jan["reincidente"].mean() if len(jan) else None,
        "falhas_unidade_ano": jan["falha"].sum() / max(ativos, 1) / (dias / 365.25)}])
    if jan.empty:
        return {"equipamentos": pd.DataFrame(columns=COLUNAS), "modelos": pd.DataFrame(), "resumo": resumo}

    e = (jan.assign(custo=jan["custo_peca"] + jan["custo_servicoexterno"]).groupby("tag")
         .agg(equipamento=("equipamento", "last"), modelo=("modelo", "last"), setor=("setor", "last"),
              criticidade=("criticidade", "last"), corretivas=("os", "count"), falhas=("falha", "sum"),
              ret=("reincidente", "sum"),
              custo=("custo", "sum")))
    e["anteriores"] = ant.groupby("tag").size().reindex(e.index).fillna(0).astype(int)
    pt = parado.reindex(e.index).fillna(0.0)
    e["motbf_dias"] = ((dias - pt) / e["falhas"]).where(e["falhas"] > 0)
    e["mttr_dias"] = reparo.groupby(fech["tag"]).mean().reindex(e.index)
    e["dias_parado"] = pt
    e["disponibilidade"] = 1 - pt / dias
    e["reincidencia"] = e["ret"] / e["corretivas"]
    e = e.sort_values(["corretivas", "motbf_dias"], ascending=[False, True]).reset_index()

    mod = jan.groupby("modelo").agg(corretivas=("os", "count"), falhas=("falha", "sum"), ret=("reincidente", "sum"))
    mod["unidades_com_falha"] = jan[jan["falha"]].groupby("modelo")["tag"].nunique().reindex(mod.index).fillna(0).astype(int)
    mod["unidades"] = mod.index.map(p["modelos_ativos"]).fillna(0).astype(int)
    mod = mod[mod["unidades"] >= int(c["modelo_min_unidades"])].copy()
    mod["falhas_unidade_ano"] = mod["falhas"] / mod["unidades"] / (dias / 365.25)
    mod["confiabilidade"] = (1 - mod["unidades_com_falha"] / mod["unidades"]).clip(lower=0)
    modelo_tag = jan.drop_duplicates("tag", keep="last").set_index("tag")["modelo"]
    parado_mod = parado[parado.index.isin(modelo_tag.index)].groupby(modelo_tag).sum().astype(float)
    mod["motbf_dias"] = ((mod["unidades"] * dias - parado_mod.reindex(mod.index).fillna(0).to_numpy(dtype=float)) / mod["falhas"]).where(mod["falhas"] > 0)
    mod["mttr_dias"] = reparo.groupby(cor.loc[fech.index, "modelo"]).mean().reindex(mod.index)
    mod["reincidencia"] = mod["ret"] / mod["corretivas"]
    mod = (mod.sort_values("falhas_unidade_ano", ascending=False).reset_index()
           [["modelo", "unidades", "corretivas", "falhas", "falhas_unidade_ano", "confiabilidade", "motbf_dias",
             "mttr_dias", "reincidencia"]])
    return {"equipamentos": e.reindex(columns=COLUNAS), "modelos": mod, "resumo": resumo}


def tabelas(p: dict, ref: str, cfg: dict) -> dict[str, pd.DataFrame]:
    """As tabelas, com o prefixo eq_ usado no banco de teste (kpi_ranking)."""
    r = {f"eq_{k}": v for k, v in analisar(p, ref, cfg).items()}
    r["eq_custos_suspeitos"] = p["custos_suspeitos"].reset_index(drop=True)
    return r


def para_leitura(df: pd.DataFrame) -> pd.DataFrame:
    return df.rename(columns=ROTULOS)

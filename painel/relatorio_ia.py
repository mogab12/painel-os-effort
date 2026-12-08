"""Exportação dos dados do mês em Markdown, para colar numa IA ou em outra ferramenta de análise.

Só dados e definições: nenhuma interpretação, classificação ou recomendação é gerada aqui."""
from __future__ import annotations

import json

import pandas as pd

from .equipamentos import para_leitura
from .indicadores import DEFINICOES, INDICADORES, SECOES, formatar, media_anterior, meses_ate


def _tabela_md(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return "_(sem dados)_\n"
    df = df.copy()
    for c in df.columns:
        if pd.api.types.is_float_dtype(df[c]):
            df[c] = df[c].map(lambda v: "" if pd.isna(v) else f"{v:.4g}")
    df = df.astype(str).replace({"nan": "", "None": "", "<NA>": ""})
    esc = lambda s: str(s).replace("|", "/").replace("\n", " ")
    linhas = ["| " + " | ".join(esc(c) for c in df.columns) + " |", "|" + "---|" * len(df.columns)]
    linhas += ["| " + " | ".join(esc(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(linhas) + "\n"


def _rk(rk: pd.DataFrame, ref: str, nome: str) -> pd.DataFrame:
    d = rk[(rk["referencia"] == ref) & (rk["ranking"] == nome)]["dados"]
    return pd.DataFrame(json.loads(d.iloc[0])) if not d.empty else pd.DataFrame()


def relatorio_ia(kpis: pd.DataFrame, rk: pd.DataFrame, ref: str, corte: pd.Timestamp, cfg: dict,
                 meses_serie: int = 13, top_equipamentos: int = 50) -> bytes:
    tot = kpis[kpis["recorte"] == "total"].pivot(index="indicador", columns="referencia", values="valor")
    meses = sorted(tot.columns)
    anterior = meses[meses.index(ref) - 1] if meses.index(ref) else None
    partes = [f"# Dados da Engenharia Clínica — {ref[5:]}/{ref[:4]}\n",
              f"Fonte: Effort (CMMS), dados até {corte:%d/%m/%Y}. Valores calculados pelo Painel MEH (versão de teste). "
              f"Técnicos FTE considerados: {cfg.get('tecnicos_fte') or 'não informado'}.\n"]

    # indicadores do mês
    linhas = []
    for ind, (secao, nome, un) in INDICADORES.items():
        if ind not in tot.index or pd.isna(tot.at[ind, ref]):
            continue
        meta = cfg["metas"].get(ind)
        linhas.append({"Seção": secao, "Indicador": nome, "Mês": formatar(tot.at[ind, ref], un),
                       "Mês anterior": formatar(tot.at[ind, anterior], un) if anterior else "",
                       "Média 12 meses anteriores": formatar(media_anterior(tot.loc[ind], ref), un),
                       "Meta": (("≥ " if meta["sentido"] == "maior" else "≤ ") + formatar(meta["valor"], un)) if meta else ""})
    df = pd.DataFrame(linhas)
    if not df.empty:
        df["ordem"] = df["Seção"].map({s: i for i, s in enumerate(SECOES)})
        df = df.sort_values("ordem", kind="stable").drop(columns="ordem")
    partes += ["## Indicadores do mês\n", _tabela_md(df)]

    # série mensal
    janela = [m for m in meses_ate(ref, meses_serie) if m in meses]
    serie = tot.reindex(columns=janela)
    serie = serie.loc[[i for i in INDICADORES if i in serie.index]]
    s = pd.DataFrame({m: [formatar(serie.at[i, m], INDICADORES[i][2]) for i in serie.index] for m in janela})
    s.insert(0, "Indicador", [INDICADORES[i][1] for i in serie.index])
    partes += [f"## Série mensal ({janela[0]} a {janela[-1]})\n", _tabela_md(s)]

    # recortes
    rec = kpis[(kpis["recorte"] != "total") & (kpis["referencia"] == ref)]
    if not rec.empty:
        rec = rec.assign(Indicador=rec["indicador"].map(lambda i: INDICADORES.get(i, ("", i, ""))[1]),
                         Valor=[formatar(v, INDICADORES.get(i, ("", "", "n"))[2]) for i, v in zip(rec["indicador"], rec["valor"])])
        partes += ["## Recortes do mês\n", _tabela_md(rec[["Indicador", "recorte", "Valor"]].rename(columns={"recorte": "Recorte"}))]

    # equipamentos e modelos (12 meses)
    res = _rk(rk, ref, "eq_resumo")
    if not res.empty:
        r = res.iloc[0]
        partes += [f"## Parque nos 12 meses ({r['inicio']} a {r['fim']})\n",
                   _tabela_md(pd.DataFrame([{
                       "Equipamentos ativos": int(r["equipamentos_ativos"]), "Corretivas": int(r["corretivas"]),
                       "Falhas": int(r["falhas"]), "Falhas por equipamento/ano": r["falhas_unidade_ano"],
                       "Confiabilidade": formatar(r.get("confiabilidade"), "pct"), "MTTR (dias)": r["mttr_dias"],
                       "Reincidência": formatar(r["reincidencia"], "pct")}]))]
    eq = _rk(rk, ref, "eq_equipamentos")
    if not eq.empty:
        eq = eq.sort_values(["falhas", "corretivas"], ascending=False).head(top_equipamentos)
        partes += [f"## Equipamentos com mais falhas (12 meses, {len(eq)} primeiros)\n", _tabela_md(para_leitura(eq))]
    mod = _rk(rk, ref, "eq_modelos")
    partes += [f"## Modelos com pelo menos {cfg['equipamentos']['modelo_min_unidades']} unidades ativas (12 meses)\n",
               _tabela_md(para_leitura(mod) if not mod.empty else mod)]

    for nome, titulo in (("causas", "Causas das corretivas fechadas no mês"),
                         ("motivos_pendencia", "Pendências concluídas no mês, por motivo")):
        partes += [f"## {titulo}\n", _tabela_md(_rk(rk, ref, nome))]

    sus = _rk(rk, ref, "eq_custos_suspeitos")
    if not sus.empty:
        partes += [f"## OS excluídas dos custos (valor acima de {formatar(cfg['custo_suspeito_os'], 'R$')})\n",
                   _tabela_md(sus)]

    partes += ["## Definições\n", _tabela_md(pd.DataFrame(DEFINICOES, columns=["Indicador", "Como é calculado"]))]
    return "\n".join(partes).encode("utf-8")

"""Página "Equipamentos (teste)": indicadores por equipamento e por modelo calculados por painel/equipamentos.py
(corretivas, falhas, MOTBF, MTTR, downtime, disponibilidade, reincidência, custo e confiabilidade).
Só aparece com INDICADORES_TESTE=true e lê o banco de teste. Mostra só dados; as definições ficam no Excel."""
from __future__ import annotations

import functools
import io
import json

import altair as alt
import pandas as pd
import streamlit as st

from . import config
from .aba_indicadores import FONTE, _eixos, escolher_mes, ler_teste
from .equipamentos import para_leitura
from .estilo import legenda_grafico, paleta
from .indicadores import DEFINICOES, carregar_cfg, formatar

P = paleta()
FORMATOS = {"Equipamento": st.column_config.TextColumn(width="medium"),
            "Corretivas (12 meses antes)": st.column_config.NumberColumn("12 meses antes"),
            "MOTBF (dias)": st.column_config.NumberColumn(format="%.0f"),
            "MTTR (dias)": st.column_config.NumberColumn(format="%.1f"),
            "Downtime (dias)": st.column_config.NumberColumn(format="%.1f"),
            "Disponibilidade": st.column_config.NumberColumn(format="percent"),
            "Confiabilidade": st.column_config.NumberColumn(format="percent"),
            "Reincidência": st.column_config.NumberColumn(format="percent"),
            "Custo de manutenção (R$)": st.column_config.NumberColumn("Custo (R$)", format="R$ %.0f"),
            "Falhas por unidade/ano": st.column_config.NumberColumn(format="%.2f")}


def _tabela(rk: pd.DataFrame, ref: str, nome: str) -> pd.DataFrame:
    d = rk[(rk["referencia"] == ref) & (rk["ranking"] == nome)]["dados"]
    return pd.DataFrame(json.loads(d.iloc[0])) if not d.empty else pd.DataFrame()


def _num(v, casas=1) -> str:
    return "—" if v is None or pd.isna(v) else f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def grafico(e: pd.DataFrame) -> alt.LayerChart:
    """Barra = corretivas nos 12 meses; traço = corretivas nos 12 meses anteriores."""
    d = e.assign(rotulo=e["tag"] + " · " + e["equipamento"].str.split(" (", regex=False).str[0].str.title().str.slice(0, 38),
                 motbf=e["motbf_dias"].map(lambda v: _num(v, 0)), mttr=e["mttr_dias"].map(_num),
                 disp=e["disponibilidade"].map(lambda v: formatar(v, "pct")))
    y = alt.Y("rotulo:N", sort=list(d["rotulo"]), title=None, axis=alt.Axis(labelLimit=330, labelPadding=8))
    dica = [alt.Tooltip("tag:N", title="TAG"), alt.Tooltip("setor:N", title="Setor"),
            alt.Tooltip("corretivas:Q", title="Corretivas (12 meses)"), alt.Tooltip("anteriores:Q", title="12 meses antes"),
            alt.Tooltip("falhas:Q", title="Falhas"), alt.Tooltip("motbf:N", title="MOTBF (dias)"),
            alt.Tooltip("mttr:N", title="MTTR (dias)"), alt.Tooltip("disp:N", title="Disponibilidade")]
    barras = alt.Chart(d).mark_bar(cornerRadiusEnd=4, height=16, color=P["destaque"]).encode(
        x=alt.X("corretivas:Q", title="corretivas", axis=alt.Axis(tickMinStep=1, orient="top")), y=y, tooltip=dica)
    fundo = alt.Chart(d).mark_tick(color="#FFFFFF", thickness=5, size=22).encode(x="anteriores:Q", y=y, tooltip=dica)
    traco = alt.Chart(d).mark_tick(color="#241F1C", thickness=2, size=20).encode(x="anteriores:Q", y=y, tooltip=dica)
    valores = alt.Chart(d).mark_text(align="left", dx=5, font=FONTE, fontSize=12, color=P["texto_graf"]).encode(
        x="corretivas:Q", y=y, text="corretivas:Q")
    return _eixos(alt.layer(barras, fundo, traco, valores).properties(height=26 * len(d)))


def _excel(e: pd.DataFrame, mod: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        para_leitura(e).to_excel(w, sheet_name="Equipamentos", index=False)
        para_leitura(mod).to_excel(w, sheet_name="Modelos", index=False)
        pd.DataFrame(DEFINICOES, columns=["Indicador", "Como é calculado"]).to_excel(w, sheet_name="Definições", index=False)
    return buf.getvalue()


def aba_equipamentos():
    st.warning("**Versão de teste.**", icon=":material/science:")
    dados = ler_teste()
    if dados is None:
        return
    kpis, rk, exe, _ = dados
    if not (rk["ranking"] == "eq_resumo").any():
        st.info("Cálculo de versão anterior: rode `python -m painel.indicadores --teste`.")
        return
    cfg = carregar_cfg(config.INDICADORES)
    meses = sorted(kpis["referencia"].unique())
    ref, _ = escolher_mes(meses, exe, "mes_equipamentos")
    e, mod, res = (_tabela(rk, ref, f"eq_{k}") for k in ("equipamentos", "modelos", "resumo"))
    r = res.iloc[0]
    ini, fim = pd.Timestamp(r["inicio"]), pd.Timestamp(r["fim"])

    st.caption(f"{ini:%d/%m/%Y} a {fim:%d/%m/%Y} · {int(r['equipamentos_ativos'])} equipamentos ativos · "
               f"{int(r['corretivas'])} corretivas · {int(r['falhas'])} falhas")
    c = st.columns(4)
    c[0].metric("Confiabilidade", formatar(r.get("confiabilidade"), "pct"))
    c[1].metric("Falhas por equipamento/ano", _num(r["falhas_unidade_ano"], 2))
    c[2].metric("MTTR", f"{_num(r['mttr_dias'])} dias")
    c[3].metric("Reincidência", formatar(r["reincidencia"], "pct"))
    if e.empty:
        return

    n = int(cfg["equipamentos"]["grafico_tamanho"])
    st.subheader("Equipamentos com mais corretivas")
    st.markdown(legenda_grafico(["corretivas (12 meses)", "corretivas (12 meses anteriores)"],
                                [P["destaque"], "#241F1C"]), unsafe_allow_html=True)
    st.altair_chart(grafico(e.head(n)), width="stretch")

    st.subheader("Por equipamento")
    f1, f2 = st.columns(2)
    setores = f1.multiselect("Setor", sorted(e["setor"].dropna().unique()), placeholder="Todos")
    crits = f2.multiselect("Criticidade", sorted(e["criticidade"].dropna().unique()), placeholder="Todas")
    f = e[(e["setor"].isin(setores) | (not setores)) & (e["criticidade"].isin(crits) | (not crits))]
    st.dataframe(para_leitura(f.drop(columns=["modelo"])), hide_index=True, width="stretch", column_config=FORMATOS,
                 height=420)

    st.subheader("Por modelo")
    if not mod.empty:
        st.dataframe(para_leitura(mod), hide_index=True, width="stretch", column_config=FORMATOS, height=420)

    st.download_button("Baixar (Excel)", functools.partial(_excel, e, mod), file_name=f"equipamentos_{ref}.xlsx",
                       icon=":material/download:",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

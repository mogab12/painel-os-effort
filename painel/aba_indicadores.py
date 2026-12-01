"""Aba "Indicadores (teste)": relatório gerencial mensal calculado por painel/indicadores.py.

Só aparece com INDICADORES_TESTE=true e lê apenas o banco de teste (dados/teste/painel_teste.db)."""
from __future__ import annotations

import json
import sqlite3

import altair as alt
import pandas as pd
import streamlit as st

from . import config
from .indicadores import INDICADORES, RANKINGS, SECOES, carregar_cfg, exportar_excel, formatar, situacao

# para colorir a variação: sobe = bom (maior) ou sobe = ruim (menor)
MELHOR = {"cumprimento_preventivas": "maior", "cobertura_plano": "maior", "disponibilidade_estimada": "maior",
          "disp_fonte_real": "maior", "qual_parada": "maior", "qual_causa": "maior", "qual_custo": "maior",
          "backlog_corretivas": "menor", "backlog_preventivas": "menor", "tempo_primeiro_atendimento_h": "menor",
          "tempo_reparo_mediana_d": "menor", "tempo_reparo_p90_d": "menor", "pendencia_dias": "menor",
          "pct_pendencia_externa": "menor", "reincidencia": "menor", "pct_causa_uso": "menor",
          "pct_corretivas": "menor"}
NOTAS = {
    "Tempo": "Tempo de reparo vai da abertura ao fechamento e inclui o tempo parado em pendência.",
    "Custos": "Só entra o que tem valor lançado na OS. Mão de obra aparece quando `custo_hora_tecnico` for "
              "preenchido em indicadores.yaml.",
    "Disponibilidade": "Estimativa de pior caso: sem parada/retorno preenchidos, conta todo o tempo com corretiva "
                       "aberta como parado. Fica mais exata à medida que a equipe preenche esses campos.",
}


@st.cache_data(show_spinner=False)
def _ler(caminho: str, mtime: float):
    con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True)
    try:
        kpis = pd.read_sql_query("SELECT * FROM kpi_mensal", con)
        rk = pd.read_sql_query("SELECT * FROM kpi_ranking", con)
        exe = pd.read_sql_query("SELECT * FROM kpi_execucao", con).iloc[-1].to_dict()
    finally:
        con.close()
    return kpis, rk, exe


def _delta(ind: str, v, va, un: str):
    if v is None or va is None or pd.isna(v) or pd.isna(va):
        return None, "off"
    d = v - va
    # o Streamlit escolhe a seta pelo sinal ASCII no início do texto
    if un == "pct":
        txt = f"{d * 100:+.1f}".replace(".", ",") + " p.p."
    else:
        txt = ("+" if d >= 0 else "-") + formatar(abs(d), un)
    sentido = MELHOR.get(ind)
    return txt, ("normal" if sentido == "maior" else "inverse" if sentido == "menor" else "off")


def aba_indicadores():
    st.warning("**Versão de teste.** Números para validar com a equipe; ainda não são oficiais.", icon=":material/science:")
    banco = config.BANCO_TESTE
    if not banco.exists():
        st.info("Ainda não há indicadores calculados. Rode `python -m painel.indicadores --teste`.")
        return
    try:
        kpis, rk, exe = _ler(str(banco), banco.stat().st_mtime)
    except Exception:
        st.info("O banco de teste ainda não tem indicadores. Rode `python -m painel.indicadores --teste`.")
        return
    cfg = carregar_cfg(config.INDICADORES)
    meses = sorted(kpis["referencia"].unique())
    corte = pd.Timestamp(exe["corte"])
    c1, c2 = st.columns([1, 3])
    ref = c1.selectbox("Mês do relatório", meses[::-1], index=meses[::-1].index(exe["relatorio"]),
                       format_func=lambda m: f"{m[5:]}/{m[:4]}" + (" (parcial)" if m == corte.strftime("%Y-%m") else ""))
    c2.caption(f"Dados do Effort até {corte:%d/%m/%Y}. Calculado em {exe['calculado_em'][:16].replace('T', ' ')}. "
               f"Comparação com o mês anterior; metas em indicadores.yaml.")

    tot = kpis[kpis["recorte"] == "total"].pivot(index="indicador", columns="referencia", values="valor")
    anterior = meses[meses.index(ref) - 1] if meses.index(ref) else None
    fora = [INDICADORES[i][1] for i in tot.index if i in INDICADORES and situacao(i, tot.at[i, ref], cfg) == "Fora da meta"]
    if fora:
        st.markdown(f"**{len(fora)} indicador{'es' if len(fora) > 1 else ''} fora da meta:** " + "; ".join(fora) + ".")

    for secao in SECOES:
        inds = [i for i, (s, _, _) in INDICADORES.items() if s == secao and i in tot.index and pd.notna(tot.at[i, ref])]
        if not inds:
            continue
        st.subheader(secao)
        for k in range(0, len(inds), 4):
            cols = st.columns(4)
            for col, ind in zip(cols, inds[k:k + 4]):
                _, nome, un = INDICADORES[ind]
                v = tot.at[ind, ref]
                va = tot.at[ind, anterior] if anterior and anterior in tot.columns else None
                delta, cor = _delta(ind, v, va, un)
                meta = cfg["metas"].get(ind)
                ajuda = None
                if meta:
                    ajuda = f"Meta {'≥' if meta['sentido'] == 'maior' else '≤'} {formatar(meta['valor'], un)}: " \
                            f"{situacao(ind, v, cfg).lower()}."
                rotulo = nome + (" ⚠" if situacao(ind, v, cfg) == "Fora da meta" else "")
                col.metric(rotulo, formatar(v, un), delta, delta_color=cor, help=ajuda)
        if secao in NOTAS:
            st.caption(NOTAS[secao])
        if secao == "Tempo":
            rec = kpis[(kpis["referencia"] == ref) & (kpis["indicador"] == "pendencia_dias") & (kpis["recorte"] != "total")]
            if not rec.empty:
                tot_p = rec["valor"].sum()
                st.caption("Dias em pendência por quem age: " + " · ".join(
                    f"{r.recorte} {r.valor / tot_p * 100:.0f}%" for r in rec.sort_values("valor", ascending=False).itertuples()))

    st.subheader("Evolução")
    opcoes = [i for i in INDICADORES if i in tot.index and tot.loc[i].notna().sum() > 1]
    ind = st.selectbox("Indicador", opcoes, format_func=lambda i: f"{INDICADORES[i][0]} · {INDICADORES[i][1]}",
                       index=opcoes.index("cumprimento_preventivas") if "cumprimento_preventivas" in opcoes else 0)
    un = INDICADORES[ind][2]
    serie = tot.loc[ind].dropna().reset_index()
    serie.columns = ["mes", "valor"]
    serie["mes"] = pd.to_datetime(serie["mes"] + "-01")
    fmt = {"pct": ".0%", "R$": ",.0f"}.get(un, ",.1f")
    linha = alt.Chart(serie).mark_line(point=True, color="#5A78B0").encode(
        x=alt.X("mes:T", title=None, axis=alt.Axis(format="%m/%y", tickCount="month")),
        y=alt.Y("valor:Q", title=None, axis=alt.Axis(format=fmt)),
        tooltip=[alt.Tooltip("mes:T", format="%m/%Y", title="Mês"), alt.Tooltip("valor:Q", format=fmt, title="Valor")])
    camadas = [linha]
    meta = cfg["metas"].get(ind)
    if meta:
        camadas.append(alt.Chart(pd.DataFrame({"meta": [meta["valor"]]})).mark_rule(
            strokeDash=[4, 4], color="#C8573B").encode(y="meta:Q"))
    st.altair_chart(alt.layer(*camadas).properties(height=260).configure_view(stroke=None),
                    width="stretch")
    if meta:
        st.caption("Linha tracejada: meta.")

    st.subheader("Rankings")
    rk_ref = rk[rk["referencia"] == ref].set_index("ranking")["dados"]
    abas = st.tabs([RANKINGS[k] for k in RANKINGS])
    formatos = {"Custo (R$)": st.column_config.NumberColumn(format="R$ %.0f"),
                "% das corretivas com causa": st.column_config.NumberColumn(format="percent"),
                "Corretivas por equip./ano": st.column_config.NumberColumn(format="%.1f"),
                "MTBF (dias)": st.column_config.NumberColumn(format="%.0f"),
                "Dias (soma)": st.column_config.NumberColumn(format="%.0f"),
                "Dias (mediana)": st.column_config.NumberColumn(format="%.1f"),
                "Pontuação": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f"),
                "Por quê": st.column_config.TextColumn(width="large")}
    janela = f"últimos {cfg['janela_ranking_meses']} meses até {ref[5:]}/{ref[:4]}"
    legendas = {"top_equipamentos": f"Corretivas abertas nos {janela}. TAGs coletivas ficam de fora.",
                "top_modelos": f"Corretivas por equipamento ativo do modelo, nos {janela}; só modelos com pelo menos "
                               f"{cfg['modelo_min_equipamentos']} equipamentos.",
                "causas": "Causa registrada nas corretivas fechadas no mês.",
                "motivos_pendencia": "Pendências concluídas no mês, por motivo; quem age vem de regras.yaml.",
                "substituicao": f"Pontuação de 0 a 1 pelos {janela}: corretivas, custo, reincidências e criticidade "
                                "(pesos em indicadores.yaml). Lista para análise, não decisão automática."}
    for aba, k in zip(abas, RANKINGS):
        with aba:
            st.caption(legendas[k])
            df = pd.DataFrame(json.loads(rk_ref.get(k, "[]")))
            st.dataframe(df, hide_index=True, width="stretch", column_config=formatos)

    arquivo = banco.parent / f"relatorio_gerencial_{ref}.xlsx"

    def _excel() -> bytes:   # só roda no clique
        if not arquivo.exists() or arquivo.stat().st_mtime < banco.stat().st_mtime:
            rankings = {r: {k: pd.DataFrame(json.loads(d)) for k, d in g.set_index("ranking")["dados"].items()}
                        for r, g in rk.groupby("referencia")}
            exportar_excel(arquivo, kpis, rankings, ref, cfg, corte + pd.Timedelta(days=1))
        return arquivo.read_bytes()
    st.download_button("Baixar relatório do mês (Excel)", _excel, file_name=arquivo.name, icon=":material/download:",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

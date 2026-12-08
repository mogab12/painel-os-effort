"""Página "Indicadores (teste)": relatório gerencial mensal calculado por painel/indicadores.py.

Só aparece com INDICADORES_TESTE=true e lê apenas o banco de teste (dados/teste/painel_teste.db).
Mostra os indicadores principais (indicadores.yaml, painel.principais);
os demais ficam numa seção de detalhe, fechada. Cada indicador é comparado com o mês anterior e com a média dos
12 meses anteriores; azul = melhorou, laranja = piorou (o sentido de "melhor" de cada indicador está em MELHOR)."""
from __future__ import annotations

import functools
import html
import json
import sqlite3

import altair as alt
import pandas as pd
import streamlit as st

from . import config
from .estilo import paleta
from .indicadores import (INDICADORES, MELHOR, RANKINGS, SECOES, carregar_cfg, exportar_excel, formatar, mes_curto,
                          media_anterior, principais, situacao)
from .indicadores import comparar as leitura
from .relatorio_ia import relatorio_ia

P = paleta()
FONTE = "'Source Sans 3', 'Segoe UI', sans-serif"
UNIDADE_ROTULO = {"pct": "%", "dias": "dias", "horas": "h", "R$": "R$", "n": "nº", "n1": "nº"}

@st.cache_data(show_spinner=False)
def _ler(caminho: str, mtime: float):
    con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True)
    try:
        kpis = pd.read_sql_query("SELECT * FROM kpi_mensal", con)
        rk = pd.read_sql_query("SELECT * FROM kpi_ranking", con)
        exe = pd.read_sql_query("SELECT * FROM kpi_execucao", con).iloc[-1].to_dict()
    finally:
        con.close()
    tot = kpis[kpis["recorte"] == "total"].pivot(index="indicador", columns="referencia", values="valor")
    return kpis, rk, exe, tot


# ---------- comparação ----------

def diferenca(v, base, un: str) -> str:
    d = v - base
    sinal = "+" if d > 0 else "−" if d < 0 else ""
    if un == "pct":
        return f"{sinal}{abs(d) * 100:.1f}".replace(".", ",") + " p.p."
    return sinal + formatar(abs(d), un)


def chip(ind: str, v, base, un: str, rotulo: str, dica: str) -> str:
    lei = leitura(ind, v, base)
    if not lei:
        return ""
    seta = {"melhor": "▲" if MELHOR.get(ind) == "maior" else "▼", "pior": "▼" if MELHOR.get(ind) == "maior" else "▲",
            "subiu": "▲", "caiu": "▼", "igual": "="}[lei]
    palavra = {"melhor": "melhor", "pior": "pior", "igual": "igual"}.get(lei, "")
    texto = "" if lei == "igual" else diferenca(v, base, un) + " "
    classe = lei if lei in ("melhor", "pior") else ""
    return (f'<span class="chip {classe}" title="{html.escape(dica)}"><i aria-hidden="true">{seta}</i>'
            f'{html.escape(texto)}<small>{html.escape(rotulo)}</small>'
            + (f' <b>{palavra}</b>' if palavra else "") + "</span>")


def sparkline(ind: str, serie: pd.Series, ref: str, un: str, media) -> str:
    s = serie[serie.index <= ref].dropna().tail(13)
    if len(s) < 2:
        return ""
    w, h, m = 118, 40, 5
    vals = list(s.values) + ([media] if media is not None else [])
    lo, hi = min(vals), max(vals)
    hi = hi if hi > lo else lo + 1
    xs = [m + i * (w - 2 * m) / (len(s) - 1) for i in range(len(s))]
    y = lambda v: h - m - (v - lo) / (hi - lo) * (h - 2 * m)
    pts = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in zip(xs, s.values))
    partes = [f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" '
              f'aria-label="Últimos {len(s)} meses de {html.escape(INDICADORES[ind][1])}">']
    if media is not None:
        partes.append(f'<line x1="{m}" x2="{w - m}" y1="{y(media):.1f}" y2="{y(media):.1f}" stroke="currentColor" '
                      f'stroke-opacity=".45" stroke-width="1" stroke-dasharray="3 3"><title>Média dos 12 meses anteriores: '
                      f'{html.escape(formatar(media, un))}</title></line>')
    partes.append(f'<polyline points="{pts}" fill="none" stroke="currentColor" stroke-opacity=".6" stroke-width="1.6" '
                  f'stroke-linejoin="round" stroke-linecap="round"/>')
    lei = leitura(ind, s.iloc[-1], media)
    cor = P["melhor"] if lei == "melhor" else P["pior"] if lei == "pior" else "currentColor"
    partes.append(f'<circle cx="{xs[-1]:.1f}" cy="{y(s.iloc[-1]):.1f}" r="4" fill="{cor}"/>')
    for x, (mes, v) in zip(xs, s.items()):   # alvos de hover maiores que o ponto
        partes.append(f'<circle cx="{x:.1f}" cy="{y(v):.1f}" r="7" fill="transparent">'
                      f'<title>{mes_curto(mes)}: {html.escape(formatar(v, un))}</title></circle>')
    return "".join(partes) + "</svg>"


def cartao(ind: str, tot: pd.DataFrame, ref: str, anterior: str | None, cfg: dict) -> str:
    _, nome, un = INDICADORES[ind]
    serie = tot.loc[ind]
    v = serie.get(ref)
    va = serie.get(anterior) if anterior else None
    media = media_anterior(serie, ref)
    meta = cfg["metas"].get(ind)
    meta_html = ""
    if meta:
        fora = situacao(ind, v, cfg) == "Fora da meta"
        sinal = "≥" if meta["sentido"] == "maior" else "≤"
        meta_html = (f'<span class="kpi-meta{" fora" if fora else ""}" title="{"Fora" if fora else "Dentro"} da meta">'
                     f'{"✗" if fora else "✓"} meta {sinal} {html.escape(formatar(meta["valor"], un))}</span>')
    chips = (chip(ind, v, va, un, f"vs {mes_curto(anterior)}" if anterior else "",
                  f"Mês anterior ({mes_curto(anterior)}): {formatar(va, un)}" if anterior else "")
             + chip(ind, v, media, un, "vs média 12m", f"Média dos 12 meses anteriores: {formatar(media, un)}"))
    return (f'<div class="kpi"><div class="kpi-nome"><span>{html.escape(nome)}</span>{meta_html}</div>'
            f'<div class="kpi-linha"><span class="kpi-valor">{html.escape(formatar(v, un))}</span>'
            f'{sparkline(ind, serie, ref, un, media)}</div><div class="kpi-chips">{chips}</div></div>')


def legenda_comparacao() -> str:
    return (f'<div class="leg-cmp"><span><i style="background:{P["melhor"]}"></i>melhorou</span>'
            f'<span><i style="background:{P["pior"]}"></i>piorou</span>'
            f'<span><i style="background:{P["neutro_cmp"]}"></i>igual ou sem sentido definido</span>'
            '<span class="suave">linha: 13 meses · tracejado: média 12 meses anteriores</span></div>')


# ---------- gráficos ----------

def _eixos(grafico):
    return (grafico.configure_view(stroke=None)
            .configure_axis(domain=False, ticks=False, gridColor=P["grade"], gridOpacity=0.2, labelColor=P["texto_graf"],
                            titleColor=P["texto_graf"], labelFont=FONTE, titleFont=FONTE, labelFontSize=12,
                            titleFontSize=12, titleFontWeight=400))


def curto(v, un: str) -> str:
    if pd.isna(v):
        return ""
    if un == "pct":
        return f"{v * 100:.0f}%"
    if un == "R$":
        return f"{v / 1000:.0f} mil" if abs(v) >= 1000 else f"{v:.0f}"
    if un in ("dias", "horas") and abs(v) < 100:
        return f"{v:.1f}".replace(".", ",")
    return f"{v:,.0f}".replace(",", ".")


def mapa_comparacao(tot: pd.DataFrame, ref: str, meses: list[str], inds: list[str] | None = None) -> alt.Chart | None:
    """Uma linha por indicador e uma coluna por mês; a cor diz se o mês foi melhor ou pior que a média do período."""
    janela = [m for m in meses if m <= ref][-12:]
    linhas = []
    for ind in inds or INDICADORES:
        if ind not in MELHOR or ind not in tot.index:
            continue
        s = tot.loc[ind, janela]
        if s.notna().sum() < 6:
            continue
        media, dp = s.mean(), s.std()
        sinal = 1 if MELHOR[ind] == "maior" else -1
        secao, nome, un = INDICADORES[ind]
        rotulo = f"{nome} ({UNIDADE_ROTULO[un]})"
        for mes, v in s.items():
            if pd.isna(v):
                continue
            z = 0.0 if not dp else max(-2.0, min(2.0, sinal * (v - media) / dp))
            lei = leitura(ind, v, media)
            linhas.append({"indicador": rotulo, "secao": secao, "mes": mes_curto(mes), "z": z, "texto": curto(v, un),
                           "valor": formatar(v, un), "media": formatar(media, un),
                           "leitura": {"melhor": "melhor que a média", "pior": "pior que a média"}.get(lei, "na média")})
    if not linhas:
        return None
    d = pd.DataFrame(linhas)
    ordem_y = list(dict.fromkeys(d["indicador"]))
    ordem_x = [mes_curto(m) for m in janela]
    ref_txt = mes_curto(ref)
    base = alt.Chart(d).encode(
        x=alt.X("mes:N", sort=ordem_x, title=None, axis=alt.Axis(orient="top", labelAngle=0, labelPadding=6,
                                                                labelFontWeight={"expr": f"datum.label == '{ref_txt}' ? 700 : 400"})),
        y=alt.Y("indicador:N", sort=ordem_y, title=None, axis=alt.Axis(labelLimit=330, labelPadding=8)))
    celulas = base.mark_rect(cornerRadius=3, stroke=P["texto_graf"], strokeWidth=2).encode(
        strokeOpacity=alt.condition(alt.datum.mes == ref_txt, alt.value(1), alt.value(0)),
        color=alt.Color("z:Q", legend=None, scale=alt.Scale(domain=[-2, 0, 2], range=[P["pior"], P["neutro_cmp"], P["melhor"]],
                                                            interpolate="lab")),
        tooltip=[alt.Tooltip("indicador:N", title="Indicador"), alt.Tooltip("mes:N", title="Mês"),
                 alt.Tooltip("valor:N", title="Valor"), alt.Tooltip("media:N", title="Média do período"),
                 alt.Tooltip("leitura:N", title="Leitura")])
    # cor fixa por condição: um campo de cor com scale=None em camada quebra o gráfico no navegador
    textos = base.mark_text(fontSize=11, font=FONTE).encode(
        text="texto:N", color=alt.condition(alt.expr.abs(alt.datum.z) >= 1.1, alt.value("#FFFFFF"), alt.value("#241F1C")))
    altura = 30 * len(ordem_y)
    return _eixos(alt.layer(celulas, textos).properties(height=altura))


def evolucao(ind: str, tot: pd.DataFrame, ref: str, cfg: dict) -> alt.VConcatChart:
    _, nome, un = INDICADORES[ind]
    s = tot.loc[ind]
    s = s[s.index <= ref].dropna()
    d = pd.DataFrame({"ref": s.index, "valor": s.values})
    d["mes"] = d["ref"].map(mes_curto)
    d["media"] = d["valor"].shift(1).rolling(12, min_periods=3).mean()
    d["delta"] = d["valor"].diff()
    d["leitura"] = [leitura(ind, v, b) if pd.notna(b) else "" for v, b in zip(d["valor"], d["valor"].shift(1))]
    d["grupo"] = d["leitura"].map({"melhor": "Melhorou", "pior": "Piorou"}).fillna("Igual / sem sentido")
    d["valor_txt"] = [formatar(v, un) for v in d["valor"]]
    d["media_txt"] = [formatar(v, un) for v in d["media"]]
    d["delta_txt"] = [diferenca(v, v - dd, un) if pd.notna(dd) else "—" for v, dd in zip(d["valor"], d["delta"])]
    d = d.tail(13 if len(d) > 13 else len(d)).reset_index(drop=True)
    ordem_x = list(d["mes"])
    fmt = {"pct": ".0%", "R$": ",.0f"}.get(un, ",.1f")
    cores = alt.Scale(domain=["Melhorou", "Piorou", "Igual / sem sentido"], range=[P["melhor"], P["pior"], P["texto_graf"]])
    x = alt.X("mes:N", sort=ordem_x, title=None, axis=alt.Axis(labelAngle=0))
    x_topo = alt.X("mes:N", sort=ordem_x, title=None, axis=alt.Axis(labels=False, grid=False))
    dica = [alt.Tooltip("mes:N", title="Mês"), alt.Tooltip("valor_txt:N", title="Valor"),
            alt.Tooltip("delta_txt:N", title="Vs mês anterior"), alt.Tooltip("media_txt:N", title="Média 12 meses antes")]

    linha = alt.Chart(d).mark_line(color=P["texto_graf"], strokeWidth=2).encode(x=x_topo, y=alt.Y("valor:Q", title=None,
                                                                                             axis=alt.Axis(format=fmt, tickCount=5)))
    pontos = alt.Chart(d).mark_point(filled=True, size=90, opacity=1, stroke="#FFFFFF", strokeWidth=1.5).encode(
        x=x_topo, y="valor:Q", color=alt.Color("grupo:N", scale=cores, legend=None), tooltip=dica)
    media = alt.Chart(d.dropna(subset=["media"])).mark_line(color=P["texto_graf"], strokeDash=[6, 4], strokeWidth=1.5,
                                                             opacity=.8).encode(x=x_topo, y="media:Q", tooltip=dica)
    prim = d.dropna(subset=["media"]).head(1)
    camadas = [media, linha, pontos,
               alt.Chart(prim).mark_text(align="left", dx=6, dy=-9, color=P["texto_graf"], font=FONTE, fontSize=12).encode(
                   x=x_topo, y="media:Q", text=alt.value("média 12m"))]
    meta = cfg["metas"].get(ind)
    if meta:
        dm = pd.DataFrame({"meta": [meta["valor"]], "rotulo": [f"meta {formatar(meta['valor'], un)}"]})
        camadas += [alt.Chart(dm).mark_rule(strokeDash=[2, 3], color=P["texto_graf"], strokeWidth=1.5).encode(y="meta:Q"),
                    alt.Chart(dm).mark_text(align="left", dx=4, dy=-7, color=P["texto_graf"], font=FONTE, fontSize=12).encode(
                        y="meta:Q", x=alt.value(0), text="rotulo:N")]
    topo = alt.layer(*camadas).properties(height=250, title=alt.TitleParams(nome, anchor="start", fontSize=14,
                                                                           font=FONTE, fontWeight=600))
    barras = alt.Chart(d.dropna(subset=["delta"])).mark_bar(cornerRadiusEnd=4, size=26).encode(
        x=x, y=alt.Y("delta:Q", title="vs mês anterior", axis=alt.Axis(format=fmt.replace(",", "+,") if un != "pct" else "+.0%",
                                                                      tickCount=4)),
        color=alt.Color("grupo:N", scale=cores, legend=None), tooltip=dica)
    zero = alt.Chart(pd.DataFrame({"z": [0]})).mark_rule(color=P["texto_graf"], opacity=.6).encode(y="z:Q")
    baixo = alt.layer(barras, zero).properties(height=120)
    return _eixos(alt.vconcat(topo, baixo, spacing=8).resolve_scale(x="shared"))


# ---------- página ----------

def ler_teste():
    """Lê o banco de teste ou mostra o aviso de que ainda não há cálculo. Devolve None se não houver dados."""
    banco = config.BANCO_TESTE
    if not banco.exists():
        st.info("Ainda não há indicadores calculados. Rode `python -m painel.indicadores --teste`.")
        return None
    try:
        kpis, rk, exe, tot = _ler(str(banco), banco.stat().st_mtime)
    except Exception:
        st.info("O banco de teste ainda não tem indicadores. Rode `python -m painel.indicadores --teste`.")
        return None
    return kpis, rk, exe, tot


def escolher_mes(meses: list[str], exe: dict, chave: str) -> tuple[str, pd.Timestamp]:
    corte = pd.Timestamp(exe["corte"])
    c1, c2 = st.columns([1, 3])
    ref = c1.selectbox("Mês do relatório", meses[::-1], index=meses[::-1].index(exe["relatorio"]), key=chave,
                       format_func=lambda m: f"{m[5:]}/{m[:4]}" + (" (parcial)" if m == corte.strftime("%Y-%m") else ""))
    c2.caption(f"Dados do Effort até {corte:%d/%m/%Y} · calculado em {exe['calculado_em'][:16].replace('T', ' ')}")
    return ref, corte


def aba_indicadores():
    st.warning("**Versão de teste.**", icon=":material/science:")
    dados = ler_teste()
    if dados is None:
        return
    kpis, rk, exe, tot = dados
    banco = config.BANCO_TESTE
    cfg = carregar_cfg(config.INDICADORES)
    meses = sorted(kpis["referencia"].unique())
    ref, corte = escolher_mes(meses, exe, "mes_indicadores")
    anterior = meses[meses.index(ref) - 1] if meses.index(ref) else None
    princ = [i for i in principais(cfg) if i in tot.index]
    resto = [i for i in INDICADORES if i in tot.index and i not in princ and pd.notna(tot.at[i, ref])]

    if config.INDICADORES_TESTE and (rk["ranking"] == "eq_equipamentos").any():
        st.page_link("paginas/equipamentos.py", label="Equipamentos e modelos",
                     icon=":material/arrow_forward:")

    # os principais
    st.subheader("Indicadores principais")
    vs_ant = [leitura(i, tot.at[i, ref], tot.at[i, anterior]) for i in princ if anterior]
    fora = [INDICADORES[i][1] for i in princ if situacao(i, tot.at[i, ref], cfg) == "Fora da meta"]
    st.caption(f"vs {mes_curto(anterior) if anterior else '—'}: {vs_ant.count('melhor')} melhoraram · "
               f"{vs_ant.count('pior')} pioraram · {len(fora)} de {len(princ)} fora da meta")
    st.markdown(legenda_comparacao(), unsafe_allow_html=True)
    st.markdown('<div class="kpis">' + "".join(cartao(i, tot, ref, anterior, cfg) for i in princ
                                               if pd.notna(tot.at[i, ref])) + "</div>", unsafe_allow_html=True)
    sus = rk[(rk["referencia"] == ref) & (rk["ranking"] == "eq_custos_suspeitos")]["dados"]
    sus = pd.DataFrame(json.loads(sus.iloc[0])) if not sus.empty else pd.DataFrame()
    if not sus.empty:
        st.caption(("Excluídas por valor acima de " + formatar(cfg["custo_suspeito_os"], "R$") + ": " + "; ".join(
            f"OS {r.os} ({r.tag}) {formatar(r.valor, 'R$')}" for r in sus.itertuples())).replace("$", "\\$"))

    st.subheader("Melhorou ou piorou, mês a mês")
    legenda_mapa = (f'<div class="leg-cmp"><span><i style="background:linear-gradient(90deg,{P["pior"]},{P["neutro_cmp"]},'
                    f'{P["melhor"]})"></i>pior que a média ← na média → melhor que a média</span></div>')
    st.markdown(legenda_mapa, unsafe_allow_html=True)
    mapa = mapa_comparacao(tot, ref, meses, princ)
    if mapa is not None:
        st.altair_chart(mapa, width="stretch")

    if cfg["painel"].get("detalhe", True) and resto:
        with st.expander(f"Detalhe: os outros {len(resto)} indicadores", icon=":material/table_rows:"):
            for secao in SECOES:
                inds = [i for i in resto if INDICADORES[i][0] == secao]
                if not inds:
                    continue
                st.markdown(f"**{secao}**")
                st.markdown('<div class="kpis">' + "".join(cartao(i, tot, ref, anterior, cfg) for i in inds) + "</div>",
                            unsafe_allow_html=True)
                if secao == "Tempo":
                    rec = kpis[(kpis["referencia"] == ref) & (kpis["indicador"] == "pendencia_dias")
                               & (kpis["recorte"] != "total")]
                    if not rec.empty and rec["valor"].sum():
                        tot_p = rec["valor"].sum()
                        st.caption("Dias em pendência por quem age: " + " · ".join(
                            f"{r.recorte} {r.valor / tot_p * 100:.0f}%"
                            for r in rec.sort_values("valor", ascending=False).itertuples()))
            st.markdown("**Mês a mês, todos os indicadores**")
            st.markdown(legenda_mapa, unsafe_allow_html=True)
            mapa_todos = mapa_comparacao(tot, ref, meses, [i for i in INDICADORES if i not in princ])
            if mapa_todos is not None:
                st.altair_chart(mapa_todos, width="stretch")

    st.subheader("Evolução de um indicador")
    opcoes = [i for i in princ + [i for i in INDICADORES if i not in princ] if i in tot.index and tot.loc[i].notna().sum() > 1]
    ind = st.selectbox("Indicador", opcoes, index=0,
                       format_func=lambda i: ("★ " if i in princ else "") + f"{INDICADORES[i][0]} · {INDICADORES[i][1]}")
    st.altair_chart(evolucao(ind, tot, ref, cfg), width="stretch")

    st.subheader("Causas e pendências")
    rk_ref = rk[rk["referencia"] == ref].set_index("ranking")["dados"]
    abas = st.tabs([RANKINGS[k] for k in RANKINGS])
    formatos = {"% das corretivas com causa": st.column_config.NumberColumn(format="percent"),
                "Dias (soma)": st.column_config.NumberColumn(format="%.0f"),
                "Dias (mediana)": st.column_config.NumberColumn(format="%.1f")}
    for aba, k in zip(abas, RANKINGS):
        with aba:
            df = pd.DataFrame(json.loads(rk_ref.get(k, "[]")))
            st.dataframe(df, hide_index=True, width="stretch", column_config=formatos)

    arquivo = banco.parent / f"relatorio_gerencial_{ref}.xlsx"

    def _excel() -> bytes:   # só roda no clique
        if not arquivo.exists() or arquivo.stat().st_mtime < banco.stat().st_mtime:
            rankings = {r: {k: pd.DataFrame(json.loads(d)) for k, d in g.set_index("ranking")["dados"].items()}
                        for r, g in rk.groupby("referencia")}
            exportar_excel(arquivo, kpis, rankings, ref, cfg, corte + pd.Timedelta(days=1))
        return arquivo.read_bytes()
    c1, c2 = st.columns(2)
    c1.download_button("Baixar relatório do mês (Excel)", _excel, file_name=arquivo.name, icon=":material/download:",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    c2.download_button("Baixar dados para análise por IA (Markdown)",
                       functools.partial(relatorio_ia, kpis, rk, ref, corte, cfg),
                       file_name=f"dados_engenharia_clinica_{ref}.md", icon=":material/description:", mime="text/markdown")

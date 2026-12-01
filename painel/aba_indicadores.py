"""Página "Indicadores (teste)": relatório gerencial mensal calculado por painel/indicadores.py.

Só aparece com INDICADORES_TESTE=true e lê apenas o banco de teste (dados/teste/painel_teste.db).
Cada indicador é comparado com o mês anterior e com a média dos 12 meses anteriores; azul = melhorou,
laranja = piorou (o sentido de "melhor" de cada indicador está em MELHOR)."""
from __future__ import annotations

import html
import json
import sqlite3

import altair as alt
import pandas as pd
import streamlit as st

from . import config
from .estilo import paleta
from .indicadores import INDICADORES, RANKINGS, SECOES, carregar_cfg, exportar_excel, formatar, situacao

P = paleta()
FONTE = "'Source Sans 3', 'Segoe UI', sans-serif"
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]

# sentido de "melhor": sobe = bom (maior) ou sobe = ruim (menor); os demais só mostram se subiu ou caiu
MELHOR = {"cumprimento_preventivas": "maior", "cobertura_plano": "maior", "disponibilidade_estimada": "maior",
          "disp_fonte_real": "maior", "qual_parada": "maior", "qual_causa": "maior", "qual_custo": "maior",
          "backlog_corretivas": "menor", "backlog_preventivas": "menor", "tempo_primeiro_atendimento_h": "menor",
          "tempo_reparo_mediana_d": "menor", "tempo_reparo_p90_d": "menor", "pendencia_dias": "menor",
          "pct_pendencia_externa": "menor", "reincidencia": "menor", "pct_causa_uso": "menor",
          "pct_corretivas": "menor"}
UNIDADE_ROTULO = {"pct": "%", "dias": "dias", "horas": "h", "R$": "R$", "n": "nº"}
NOTAS = {
    "Tempo": "Tempo de reparo vai da abertura ao fechamento e inclui o tempo parado em pendência.",
    "Custos": "Só entra o que tem valor lançado na OS. Mão de obra aparece quando `custo_hora_tecnico` for "
              "preenchido em indicadores.yaml.",
    "Disponibilidade": "Estimativa de pior caso: sem parada/retorno preenchidos, conta todo o tempo com corretiva "
                       "aberta como parado. Fica mais exata à medida que a equipe preenche esses campos.",
}
NA_MEDIA = 0.02   # diferença relativa abaixo disso conta como "igual"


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


def mes_curto(ref: str) -> str:
    return f"{MESES[int(ref[5:]) - 1]}/{ref[2:4]}"


# ---------- comparação ----------

def leitura(ind: str, v, base) -> str:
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


def diferenca(v, base, un: str) -> str:
    d = v - base
    sinal = "+" if d > 0 else "−" if d < 0 else ""
    if un == "pct":
        return f"{sinal}{abs(d) * 100:.1f}".replace(".", ",") + " p.p."
    return sinal + formatar(abs(d), un)


def media_anterior(serie: pd.Series, ref: str, n: int = 12):
    antes = serie[serie.index < ref].dropna().tail(n)
    return antes.mean() if len(antes) >= 3 else None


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
            f'<span><i style="background:{P["neutro_cmp"]}"></i>igual, ou indicador sem "melhor" definido (só subiu ▲ ou caiu ▼)</span>'
            '<span class="suave">Linha: últimos 13 meses · tracejado: média dos 12 meses anteriores · '
            'ponto: o mês</span></div>')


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


def mapa_comparacao(tot: pd.DataFrame, ref: str, meses: list[str]) -> alt.Chart | None:
    """Uma linha por indicador e uma coluna por mês; a cor diz se o mês foi melhor ou pior que a média do período."""
    janela = [m for m in meses if m <= ref][-12:]
    linhas = []
    for ind in INDICADORES:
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

def aba_indicadores():
    st.warning("**Versão de teste.** Números para validar com a equipe; ainda não são oficiais.", icon=":material/science:")
    banco = config.BANCO_TESTE
    if not banco.exists():
        st.info("Ainda não há indicadores calculados. Rode `python -m painel.indicadores --teste`.")
        return
    try:
        kpis, rk, exe, tot = _ler(str(banco), banco.stat().st_mtime)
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
               f"Metas em indicadores.yaml.")
    anterior = meses[meses.index(ref) - 1] if meses.index(ref) else None

    # resumo: quantos melhoraram e pioraram
    vs_ant = [leitura(i, tot.at[i, ref], tot.at[i, anterior]) for i in MELHOR if i in tot.index and anterior]
    vs_med = [leitura(i, tot.at[i, ref], media_anterior(tot.loc[i], ref)) for i in MELHOR if i in tot.index]
    fora = [INDICADORES[i][1] for i in tot.index if i in INDICADORES and situacao(i, tot.at[i, ref], cfg) == "Fora da meta"]
    st.markdown(
        f'<p class="faixa-titulo">Em {mes_curto(ref)}, comparado a {mes_curto(anterior) if anterior else "—"}: '
        f'<b style="color:{P["melhor"]}">▲ {vs_ant.count("melhor")} melhoraram</b> e '
        f'<b style="color:{P["pior"]}">▼ {vs_ant.count("pior")} pioraram</b>. Comparado à média dos 12 meses anteriores: '
        f'{vs_med.count("melhor")} melhores e {vs_med.count("pior")} piores. '
        f'<b>{len(fora)}</b> fora da meta.</p>', unsafe_allow_html=True)
    if fora:
        st.caption("Fora da meta: " + "; ".join(fora) + ".")
    st.markdown(legenda_comparacao(), unsafe_allow_html=True)

    for secao in SECOES:
        inds = [i for i, (s, _, _) in INDICADORES.items() if s == secao and i in tot.index and pd.notna(tot.at[i, ref])]
        if not inds:
            continue
        st.subheader(secao)
        st.markdown('<div class="kpis">' + "".join(cartao(i, tot, ref, anterior, cfg) for i in inds) + "</div>",
                    unsafe_allow_html=True)
        if secao in NOTAS:
            st.caption(NOTAS[secao])
        if secao == "Tempo":
            rec = kpis[(kpis["referencia"] == ref) & (kpis["indicador"] == "pendencia_dias") & (kpis["recorte"] != "total")]
            if not rec.empty and rec["valor"].sum():
                tot_p = rec["valor"].sum()
                st.caption("Dias em pendência por quem age: " + " · ".join(
                    f"{r.recorte} {r.valor / tot_p * 100:.0f}%" for r in rec.sort_values("valor", ascending=False).itertuples()))

    st.subheader("Melhorou ou piorou, mês a mês")
    st.caption("Cada célula compara o mês com a média do próprio indicador nos 12 meses mostrados: quanto mais forte a "
               "cor, mais longe da média. O mês do relatório tem contorno. Passe o mouse para ver valor e média.")
    st.markdown(f'<div class="leg-cmp"><span><i style="background:linear-gradient(90deg,{P["pior"]},{P["neutro_cmp"]},'
                f'{P["melhor"]})"></i>pior que a média ← na média → melhor que a média</span></div>',
                unsafe_allow_html=True)
    mapa = mapa_comparacao(tot, ref, meses)
    if mapa is not None:
        st.altair_chart(mapa, width="stretch")

    st.subheader("Evolução de um indicador")
    opcoes = [i for i in INDICADORES if i in tot.index and tot.loc[i].notna().sum() > 1]
    ind = st.selectbox("Indicador", opcoes, format_func=lambda i: f"{INDICADORES[i][0]} · {INDICADORES[i][1]}",
                       index=opcoes.index("cumprimento_preventivas") if "cumprimento_preventivas" in opcoes else 0)
    st.altair_chart(evolucao(ind, tot, ref, cfg), width="stretch")
    st.caption("Em cima: o valor de cada mês (ponto azul = melhorou em relação ao mês anterior, laranja = piorou), a média "
               "dos 12 meses anteriores (tracejado) e a meta (pontilhado). Embaixo: quanto mudou de um mês para o outro.")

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

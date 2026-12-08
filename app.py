# streamlit run app.py
"""Entrada do painel: página, estilo, senha e a navegação entre as partes do app (pasta paginas/)."""
from __future__ import annotations

import streamlit as st

from painel import config
from painel.estilo import css

st.set_page_config(page_title="Painel MEH", page_icon=":material/stethoscope:", layout="wide")
st.markdown(css(), unsafe_allow_html=True)

if config.SENHA_PAINEL:
    if not st.session_state.get("ok"):
        st.title("Painel da MEH")
        s = st.text_input("Senha", type="password", autocomplete="current-password")
        if s and s == config.SENHA_PAINEL:
            st.session_state.ok = True
            st.rerun()
        elif s:
            st.error("Senha incorreta. Confira e tente de novo.")
        st.stop()

paginas = [st.Page("paginas/fila.py", title="Fila de OS", icon=":material/assignment:", default=True)]
if config.INDICADORES_TESTE:
    paginas.append(st.Page("paginas/indicadores.py", title="Indicadores (teste)", icon=":material/monitoring:"))
    paginas.append(st.Page("paginas/equipamentos.py", title="Equipamentos (teste)", icon=":material/build:"))
paginas.append(st.Page("paginas/historico.py", title="Histórico do Effort", icon=":material/history:"))
st.navigation(paginas, position="top").run()

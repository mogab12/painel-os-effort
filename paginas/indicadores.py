"""Indicadores gerenciais mensais (em teste; só aparece com INDICADORES_TESTE=true)."""
import streamlit as st

from painel.aba_indicadores import aba_indicadores

st.title("Indicadores gerenciais")
aba_indicadores()

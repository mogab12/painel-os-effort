"""Indicadores por equipamento e modelo (em teste; só aparece com INDICADORES_TESTE=true)."""
import streamlit as st

from painel.aba_equipamentos import aba_equipamentos

st.title("Equipamentos")
aba_equipamentos()

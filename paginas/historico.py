"""Histórico mensal dos cadastros do Effort."""
import streamlit as st

from painel import config
from painel.aba_historico import aba_historico
from painel.banco import Banco

st.title("Histórico do Effort")
aba_historico(Banco(config.BANCO), config.RAIZ / "alertas.yaml")

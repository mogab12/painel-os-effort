import datetime as dt

import pandas as pd

from painel.emails import Aviso, corpo_html, montar_avisos

REGRAS = [
    {"nome": "Suas OS", "para": "tecnico", "depende_de": ["MEH"], "expirada_ha_dias": 0},
    {"nome": "Compras", "para": "compras", "depende_de": ["Suprimentos / financeiro"], "expirada_ha_dias": 7},
    {"nome": "Chefia", "para": "chefia", "depende_de": "todos", "expirada_ha_dias": 30},
]
DEST = {"tecnicos": {"TECNICO A": ["a@exemplo.br"]}, "grupos": {"compras": ["c@exemplo.br"]}}


def os_(n, resp, depende, dias):
    return {"os": n, "codigo": "BINF-0001", "equipamento": "BOMBA", "setor": "UTI", "ultima_pendencia": "(MEH) X",
            "pendencia_prazo": "01/11/2026 10:00", "responsavel": resp, "depende_de": depende,
            "dias_para_vencer": -dias if dias is not None else float("nan"), "expirada": dias is not None and dias > 0,
            "acao_sugerida": "Fazer"}


DF = pd.DataFrame([os_("1", "TECNICO A", "MEH", 3), os_("2", "TECNICO B", "MEH", 40),
                   os_("3", "TECNICO A", "Suprimentos / financeiro", 5), os_("4", "TECNICO A", "Suprimentos / financeiro", 9),
                   os_("5", "TECNICO A", "MEH", None)])


def test_um_aviso_por_regra_e_destinatario():
    av = {(a.regra, a.destino): a for a in montar_avisos(DF, REGRAS, DEST)}
    assert set(av) == {("Suas OS", "TECNICO A"), ("Suas OS", "TECNICO B"), ("Compras", "compras"), ("Chefia", "chefia")}
    assert list(av[("Suas OS", "TECNICO A")].itens["os"]) == ["1"]       # a 5 não venceu
    assert av[("Suas OS", "TECNICO A")].para == ["a@exemplo.br"]
    assert av[("Suas OS", "TECNICO B")].para == []                       # sem endereço cadastrado
    assert list(av[("Compras", "compras")].itens["os"]) == ["4"]           # só vencidas há 7 dias ou mais
    assert list(av[("Chefia", "chefia")].itens["os"]) == ["2"]


def test_corpo_mostra_vencidas_e_aviso_de_teste():
    a = next(x for x in montar_avisos(DF, REGRAS, DEST) if x.destino == "compras")
    h = corpo_html(a, teste=True)
    assert "TESTE" in h and "c@exemplo.br" in h and "9 dias" in h and "Técnico" in h
    h = corpo_html(Aviso("Suas OS", "TECNICO A", [], DF.iloc[:1].assign(vencida_ha=3), tecnico=True))
    assert "Olá, Tecnico." in h and "<th>Técnico</th>" not in h and "TESTE" not in h


def test_nao_repete_no_mesmo_dia(tmp_path):
    from painel.banco import Banco
    b = Banco(tmp_path / "t.db")
    hoje = dt.date(2026, 11, 25)
    b.registrar_email(hoje, "Suas OS", "TECNICO A", "x@y", 2, "teste")
    assert b.email_enviado(hoje, "Suas OS", "TECNICO A", teste=True)
    assert not b.email_enviado(hoje, "Suas OS", "TECNICO A", teste=False)   # teste não bloqueia o envio real
    assert not b.email_enviado(dt.date(2026, 11, 26), "Suas OS", "TECNICO A", teste=True)

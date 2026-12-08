from pathlib import Path

import pandas as pd
import pytest

from painel import equipamentos as E
from painel import indicadores as I
from painel.regras import Regras

RAIZ = Path(__file__).resolve().parents[1]
REGRAS = Regras.carregar(RAIZ / "regras.yaml")
CFG = I.carregar_cfg(RAIZ / "indicadores.yaml")


def brutos(fech=(), abertas=(), ativ=(), equip=()):
    df = lambda linhas, cols: pd.DataFrame(list(linhas), columns=cols).astype("string")
    return {
        "fech": df(fech, ["os", "tag", "equipamento", "setor", "tipo", "abertura", "fechamento"]),
        "abertas": df(abertas, ["os", "tag", "equipamento", "setor", "tipo", "abertura", "lido_em"]),
        "det": df((), ["os", "abertura", "fechamento", "parada", "funcionamento"]),
        "ativ": df(ativ, ["os", "tipo", "data", "descricao", "fechada_em", "causa", "quantidade", "valor_total"]),
        "equip": df(equip, ["tag", "descricao", "modelo", "fabricante", "setor", "criticidade", "tem_plano",
                            "tem_contrato", "situacao", "inativo"]),
        "contratos": df((), ["numero", "fornecedor", "vigencia_inicio", "vigencia_fim", "valor"]),
    }


def eq(tag, setor, desc="BOMBA", modelo="X", fab="F", crit="ALTA", plano="SIM", contrato="NÃO"):
    return [tag, desc, modelo, fab, setor, crit, plano, contrato, "PROPRIO", "NÃO"]


ABERTA_NOV = ["99", "Z-9", "M", "UTI", "CORRETIVA", "01/11/2026", "2026-11-25T09:00:00"]   # dados até novembro


def preparar(fech, equip, det=(), ativ=()):
    b = brutos(fech=fech, abertas=[ABERTA_NOV], ativ=ativ, equip=equip)
    b["det"] = pd.DataFrame(list(det), columns=["os", "abertura", "fechamento", "parada", "funcionamento"]).astype("string")
    return I.preparar(b, REGRAS, CFG)


def test_mtbf_mttr_e_disponibilidade_por_equipamento():
    fech = [["1", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/03/2026", "02/03/2026"],    # 1 dia
            ["2", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/08/2026", "11/08/2026"],    # 10 dias, mas parada de 2
            ["3", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/09/2025", "02/09/2025"]]    # janela anterior
    det = [["2", "01/08/2026 00:00", "11/08/2026 00:00", "03/08/2026 00:00", "05/08/2026 00:00"]]
    p = preparar(fech, [eq("A-1", "UTI"), eq("A-2", "UTI"), eq("A-3", "UTI")], det=det)
    r = E.analisar(p, "2026-10", CFG)
    a = r["equipamentos"].set_index("tag").loc["A-1"]
    dias = 365                                                    # 01/11/2025 a 31/10/2026
    assert a["corretivas"] == 2 and a["anteriores"] == 1
    assert a["mttr_dias"] == pytest.approx((1 + 2) / 2)
    assert a["motbf_dias"] == pytest.approx((dias - 3) / 2)
    assert a["disponibilidade"] == pytest.approx(1 - 3 / dias)
    assert a["reincidencia"] == 0
    m = r["modelos"].set_index("modelo").loc["BOMBA - X (F)"]
    assert m["unidades"] == 3 and m["corretivas"] == 2
    assert m["falhas_unidade_ano"] == pytest.approx(2 / 3 / (dias / 365.25))
    assert m["motbf_dias"] == pytest.approx((3 * dias - 3) / 2)       # 3 unidades, menos os 3 dias parados
    res = r["resumo"].iloc[0]
    assert res["inicio"] == "2025-11-01" and res["equipamentos_ativos"] == 3


def test_paradas_sobrepostas_nao_contam_duas_vezes_e_reincidencia():
    fech = [["1", "T-1", "TERMO - 105 (CISA)", "CME", "CORRETIVA", "01/05/2026", "11/05/2026"],
            ["2", "T-1", "TERMO - 105 (CISA)", "CME", "CORRETIVA", "06/05/2026", "16/05/2026"],   # sobrepõe 5 dias
            ["3", "T-1", "TERMO - 105 (CISA)", "CME", "CORRETIVA", "20/05/2026", "21/05/2026"]]   # volta em 4 dias
    p = preparar(fech, [eq("T-1", "CME", desc="TERMO", modelo="105", fab="CISA")])
    a = E.analisar(p, "2026-10", CFG)["equipamentos"].set_index("tag").loc["T-1"]
    assert a["disponibilidade"] == pytest.approx(1 - 16 / 365)    # 01 a 16/05 + 1 dia
    assert a["reincidencia"] == pytest.approx(1 / 3)          # a 2 abriu antes de a 1 fechar: não conta
    assert set(E.analisar(p, "2026-10", CFG)["equipamentos"].columns) == set(E.COLUNAS)


def test_corretiva_que_nao_e_falha_fica_fora_do_mtbf():
    fech = [["1", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/03/2026", "02/03/2026"],
            ["2", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/05/2026", "02/05/2026"],    # instalação
            ["3", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/07/2026", "02/07/2026"]]    # dúvida
    ativ = [["2", "ocorrenciasolucionada", "01/05/2026 08:00", "X", "", "INSTALAÇÃO", "", ""],
            ["3", "ocorrenciasolucionada", "01/07/2026 08:00", "DÚVIDAS", "", "", "", ""]]
    p = preparar(fech, [eq("A-1", "UTI")], ativ=ativ)
    a = E.analisar(p, "2026-10", CFG)["equipamentos"].set_index("tag").loc["A-1"]
    assert a["corretivas"] == 3 and a["falhas"] == 1
    assert a["motbf_dias"] == pytest.approx(365 - 3)


def test_custo_suspeito_fica_fora_das_contas():
    b = brutos(fech=[["1", "G-1", "GASTRO - W (F)", "END", "CORRETIVA", "01/10/2026", "02/10/2026"],
                     ["2", "G-2", "GASTRO - W (F)", "END", "CORRETIVA", "01/10/2026", "02/10/2026"]],
               abertas=[["9", "Z-1", "M", "UTI", "CORRETIVA", "01/11/2026", "2026-11-25T09:00:00"]],
               ativ=[["1", "servicoexterno", "02/10/2026", "REPARO", "", "", "1 UN", "24.673.160,00"],
                     ["2", "peca", "02/10/2026", "CABO", "", "", "1 UN", "500,00"]])
    p = I.preparar(b, REGRAS, CFG)
    k = I.indicadores_mes(p, "2026-10", CFG)
    custo = k[(k["indicador"] == "custo_servicos_externos") & (k["recorte"] == "total")]["valor"].iloc[0]
    assert custo == 0
    assert list(p["custos_suspeitos"]["os"]) == ["1"]
    assert p["custos_suspeitos"]["valor"].iloc[0] == pytest.approx(24_673_160)


def test_preventivas_em_3_meses():
    prev = [["1", "A", "M", "UTI", "PREVENTIVA", "01/07/2026", "05/07/2026"],     # vence 31/07: fora (julho)
            ["2", "B", "M", "UTI", "PREVENTIVA", "01/08/2026", "30/09/2026"],     # vence 31/08: atrasou
            ["3", "C", "M", "UTI", "PREVENTIVA", "05/09/2026", "06/09/2026"],     # vence 05/10: cumprida
            ["4", "D", "M", "UTI", "PREVENTIVA", "02/07/2026", "03/07/2026"],     # vence 01/08: cumprida
            ["5", "E", "M", "UTI", "PREVENTIVA", "01/05/2026", "02/05/2026"]]     # vence 31/05: fora
    b = brutos(fech=prev, abertas=[["9", "Z", "M", "UTI", "CORRETIVA", "01/11/2026", "2026-11-25T09:00:00"]])
    k = I.indicadores_mes(I.preparar(b, REGRAS, CFG), "2026-10", CFG)
    v = lambda ind: k[(k["indicador"] == ind) & (k["recorte"] == "total")]["valor"].iloc[0]
    assert v("cumprimento_preventivas") == 1.0                                 # só a 3 vence em outubro
    assert v("cumprimento_preventivas_3m") == pytest.approx(2 / 3)             # 2, 3 e 4 vencem de agosto a outubro


def test_configuracao_parcial_completa_com_o_padrao(tmp_path):
    y = tmp_path / "i.yaml"
    y.write_text("painel:\n  principais: [reincidencia, nao_existe]\nequipamentos:\n  janela_meses: 6\n")
    cfg = I.carregar_cfg(y)
    assert I.principais(cfg) == ["reincidencia"]
    assert cfg["painel"]["detalhe"] is True
    assert cfg["equipamentos"]["janela_meses"] == 6
    assert cfg["equipamentos"]["modelo_min_unidades"] == 3


def test_confiabilidade_e_downtime():
    fech = [["1", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "01/03/2026", "03/03/2026"]]
    p = preparar(fech, [eq("A-1", "UTI"), eq("A-2", "UTI"), eq("A-3", "UTI"), eq("A-4", "UTI")])
    r = E.analisar(p, "2026-10", CFG)
    assert r["resumo"].at[0, "confiabilidade"] == pytest.approx(3 / 4)
    assert r["modelos"].set_index("modelo").at["BOMBA - X (F)", "confiabilidade"] == pytest.approx(3 / 4)
    assert r["equipamentos"].set_index("tag").at["A-1", "dias_parado"] == pytest.approx(2)

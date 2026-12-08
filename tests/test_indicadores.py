import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from painel import indicadores as I
from painel.regras import Regras

RAIZ = Path(__file__).resolve().parents[1]
REGRAS = Regras.carregar(RAIZ / "regras.yaml")
CFG = I.carregar_cfg(RAIZ / "indicadores.yaml")


def brutos(fech=(), abertas=(), det=(), ativ=(), equip=(), contratos=()):
    df = lambda linhas, cols: pd.DataFrame(list(linhas), columns=cols).astype("string")
    return {
        "fech": df(fech, ["os", "tag", "equipamento", "setor", "tipo", "abertura", "fechamento"]),
        "abertas": df(abertas, ["os", "tag", "equipamento", "setor", "tipo", "abertura", "lido_em"]),
        "det": df(det, ["os", "abertura", "fechamento", "parada", "funcionamento"]),
        "ativ": df(ativ, ["os", "tipo", "data", "descricao", "fechada_em", "causa", "quantidade", "valor_total"]),
        "equip": df(equip, ["tag", "descricao", "modelo", "fabricante", "setor", "criticidade", "tem_plano", "inativo"]),
        "contratos": df(contratos, ["numero", "fornecedor", "vigencia_inicio", "vigencia_fim", "valor"]),
    }


def valor(kpis, ind, recorte="total"):
    v = kpis[(kpis["indicador"] == ind) & (kpis["recorte"] == recorte)]["valor"]
    return None if v.empty else v.iloc[0]


def calcular(b, ref="2026-10"):
    p = I.preparar(b, REGRAS, CFG)
    return I.indicadores_mes(p, ref, CFG), p


def test_execucao_e_backlog():
    b = brutos(fech=[["1", "A-1", "BOMBA - X (F)", "UTI", "CORRETIVA", "05/10/2026", "10/10/2026"],
                     ["2", "A-2", "BOMBA - X (F)", "UTI", "CORRETIVA", "20/09/2026", "05/11/2026"],
                     ["3", "A-3", "BOMBA - X (F)", "UTI", "PREVENTIVA", "01/09/2026", "15/09/2026"],   # vence 01/10, cumpriu
                     ["4", "A-4", "BOMBA - X (F)", "UTI", "PREVENTIVA", "10/09/2026", "20/10/2026"]],  # vence 10/10, atrasou
               abertas=[["5", "A-5", "BOMBA - X (F)", "UTI", "CORRETIVA", "15/10/2026", "2026-11-25T09:00:00"]])
    k, _ = calcular(b)
    assert valor(k, "corretivas_abertas") == 2          # 1 e 5
    assert valor(k, "corretivas_fechadas") == 1         # 1
    assert valor(k, "backlog_corretivas") == 2          # 2 (fecha em novembro) e 5 (aberta)
    assert valor(k, "cumprimento_preventivas") == 0.5
    assert valor(k, "pct_corretivas") == 0.5            # 1 corretiva e 1 preventiva fechadas em outubro


def test_tempos_usam_hora_do_detalhe_e_primeiro_servico():
    b = brutos(fech=[["1", "A-1", "M", "UTI", "CORRETIVA", "01/10/2026", "03/10/2026"]],
               det=[["1", "01/10/2026 08:00", "03/10/2026 20:00", "", ""]],
               ativ=[["1", "ocorrenciasolucionada", "01/10/2026 08:00", "DEFEITO", "", "DESGASTE NATURAL", "", ""],
                     ["1", "servico", "01/10/2026 14:00", "TÉCNICO", "", "", "00:30", "0,00"]],
               abertas=[["9", "Z-1", "M", "UTI", "PREVENTIVA", "01/10/2026", "2026-10-31T10:00:00"]])
    k, _ = calcular(b)
    assert valor(k, "mttr_d") == pytest.approx(2.5)
    assert valor(k, "tempo_resposta_h") == pytest.approx(6.0)   # a ocorrência leva a hora da abertura
    assert valor(k, "qual_causa") == 1.0


def test_reincidencia_ignora_tag_coletiva():
    b = brutos(fech=[["1", "A-1", "MONITOR - Y (F)", "UTI", "CORRETIVA", "01/09/2026", "20/09/2026"],
                     ["2", "A-1", "MONITOR - Y (F)", "UTI", "CORRETIVA", "05/10/2026", "06/10/2026"],   # 15 dias depois
                     ["3", "F-1", "FLUXOMETRO - O2 (DIVERSOS)", "UTI", "CORRETIVA", "01/09/2026", "02/09/2026"],
                     ["4", "F-1", "FLUXOMETRO - O2 (DIVERSOS)", "CC", "CORRETIVA", "03/10/2026", "04/10/2026"]])
    k, p = calcular(b)
    assert "F-1" in p["coletivas"]
    assert valor(k, "reincidencia") == 1.0              # só a OS 2 conta, e é reincidente


def test_custos_e_rateio_de_contrato():
    b = brutos(fech=[["1", "A-1", "M", "UTI", "CORRETIVA", "01/10/2026", "02/10/2026"]],
               ativ=[["1", "peca", "02/10/2026", "CABO", "", "", "2 UN", "1.200,50"],
                     ["1", "servicoexterno", "02/10/2026", "REPARO", "", "", "1 UN", "300,00"]],
               abertas=[["9", "A-9", "M", "UTI", "CORRETIVA", "01/11/2026", "2026-11-25T09:00:00"]],  # mês completo
               contratos=[["10", "ALFA", "01/01/2026", "01/01/2027", "36.500,00"],       # 100/dia
                          ["10 (2)", "ALFA", "01/01/2026", "01/01/2027", "36.500,00"]])  # repetição da exportação
    k, _ = calcular(b)
    assert valor(k, "custo_pecas") == pytest.approx(1200.5)
    assert valor(k, "custo_servicos_externos") == pytest.approx(300)
    assert valor(k, "custo_contratos") == pytest.approx(3100)          # 31 dias
    assert pd.isna(valor(k, "custo_mao_de_obra"))                      # sem custo-hora configurado


def test_disponibilidade_usa_parada_quando_existe_e_une_sobreposicoes():
    eq = [["A-1", "MONITOR", "Y", "F", "UTI", "ALTA", "SIM", "NÃO"], ["A-2", "MONITOR", "Y", "F", "UTI", "ALTA", "SIM", "NÃO"]]
    b = brutos(fech=[["1", "A-1", "MONITOR - Y (F)", "UTI", "CORRETIVA", "01/10/2026", "11/10/2026"],
                     ["2", "A-1", "MONITOR - Y (F)", "UTI", "CORRETIVA", "06/10/2026", "16/10/2026"],
                     ["3", "A-2", "MONITOR - Y (F)", "UTI", "CORRETIVA", "01/10/2026", "31/10/2026"]],
               det=[["3", "01/10/2026 00:00", "31/10/2026 00:00", "10/10/2026 00:00", "11/10/2026 00:00"]],
               equip=eq)
    k, _ = calcular(b)
    parado_h = 15 * 24 + 1 * 24          # A-1: 01 a 16/10 sem contar a sobreposição; A-2: só o dia parado
    assert valor(k, "disponibilidade_estimada") == pytest.approx(1 - parado_h / (2 * 31 * 24))
    assert valor(k, "disp_fonte_real") == pytest.approx(1 / 3)


def test_pendencia_por_quem_age():
    b = brutos(fech=[["1", "A-1", "M", "UTI", "CORRETIVA", "01/10/2026", "20/10/2026"]],
               ativ=[["1", "pendenciaconcluida", "01/10/2026 00:00", "(MEH) AGUARDANDO PEÇA", "05/10/2026 00:00", "", "", ""],
                     ["1", "pendenciaconcluida", "05/10/2026 00:00", "(MEH) AGUARDANDO ANALISE DO EQUIPAMENTO",
                      "06/10/2026 00:00", "", "", ""]])
    k, _ = calcular(b)
    assert valor(k, "pendencia_dias") == pytest.approx(5)
    assert valor(k, "pendencia_dias", "Suprimentos / financeiro") == pytest.approx(4)
    assert valor(k, "pct_pendencia_externa") == pytest.approx(0.8)


def test_sem_flag_nao_faz_nada(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["indicadores"])
    with pytest.raises(SystemExit, match="--teste"):
        I.main()


def test_nunca_escreve_no_banco_de_origem(tmp_path):
    origem = tmp_path / "prod.db"
    con = sqlite3.connect(origem)
    con.executescript("""
        CREATE TABLE hist_os_fechadas (os, tag, equipamento, setor, tipo, abertura, fechamento);
        INSERT INTO hist_os_fechadas VALUES ('1','A-1','M','UTI','CORRETIVA','01/10/2026','05/10/2026');
        CREATE TABLE os_abertas (os, tag, equipamento, setor, tipo, abertura, lido_em);
        CREATE TABLE os_detalhe (os, abertura, fechamento, parada, funcionamento);
        CREATE TABLE os_atividades (os, tipo, data, descricao, fechada_em, causa, quantidade, valor_total);
        CREATE TABLE hist_equipamentos (tag, descricao, modelo, fabricante, setor, criticidade, tem_plano, inativo, ate);
        CREATE TABLE hist_contratos (numero, fornecedor, vigencia_inicio, vigencia_fim, valor);
    """)
    con.commit()
    con.close()
    antes = origem.read_bytes()
    r = I.executar(origem, tmp_path / "teste" / "t.db", tmp_path / "teste", 2, None, RAIZ / "indicadores.yaml",
                   RAIZ / "regras.yaml")
    assert origem.read_bytes() == antes
    assert r["excel"].exists()
    tabelas = {t for (t,) in sqlite3.connect(tmp_path / "teste" / "t.db").execute("SELECT name FROM sqlite_master")}
    assert {"kpi_mensal", "kpi_ranking"} <= tabelas
    with pytest.raises(SystemExit):
        I.executar(origem, origem, tmp_path, 2, None, RAIZ / "indicadores.yaml", RAIZ / "regras.yaml")


def test_tempos_sao_medias_e_mantenabilidade_usa_prazo_por_criticidade():
    eq = [["A-1", "M", "Y", "F", "UTI", "ALTA", "SIM", "NÃO"], ["A-2", "M", "Y", "F", "UTI", "BAIXA", "SIM", "NÃO"]]
    b = brutos(fech=[["1", "A-1", "M - Y (F)", "UTI", "CORRETIVA", "01/10/2026", "02/10/2026"],     # 1 dia, prazo 2
                     ["2", "A-1", "M - Y (F)", "UTI", "CORRETIVA", "05/10/2026", "10/10/2026"],     # 5 dias, prazo 2
                     ["3", "A-2", "M - Y (F)", "UTI", "CORRETIVA", "01/10/2026", "13/10/2026"]],    # 12 dias, prazo 10
               abertas=[["9", "Z-1", "M", "UTI", "PREVENTIVA", "01/10/2026", "2026-11-25T09:00:00"]], equip=eq)
    k, _ = calcular(b)
    assert valor(k, "mttr_d") == pytest.approx((1 + 5 + 12) / 3)       # média, não mediana (5)
    assert valor(k, "mantenabilidade") == pytest.approx(1 / 3)
    assert valor(k, "mttr_d", "ALTA") == pytest.approx(3)


def test_fluxo_carga_por_tecnico_e_custo_medio():
    b = brutos(fech=[["1", "A-1", "M", "UTI", "CORRETIVA", "01/10/2026", "02/10/2026"],
                     ["2", "A-2", "M", "UTI", "PREVENTIVA", "01/09/2026", "03/10/2026"],
                     ["3", "A-3", "M", "UTI", "CORRETIVA", "02/10/2026", "04/10/2026"]],
               ativ=[["1", "peca", "02/10/2026", "CABO", "", "", "1 UN", "300,00"],
                     ["3", "peca", "04/10/2026", "CABO", "", "", "1 UN", "100,00"]],
               abertas=[["9", "Z-1", "M", "UTI", "CORRETIVA", "20/10/2026", "2026-11-25T09:00:00"]])
    cfg = {**CFG, "tecnicos_fte": 2}
    k = I.indicadores_mes(I.preparar(b, REGRAS, cfg), "2026-10", cfg)
    assert valor(k, "fluxo_os") == pytest.approx(3 / 3)               # abertas em out: 1, 3, 9; fechadas: 1, 2, 3
    assert valor(k, "os_por_tecnico") == pytest.approx(3 / 2)
    assert valor(k, "custo_medio_os") == pytest.approx(200)           # (300 + 100) ÷ 2 OS com custo


def test_erro_de_uso_nao_conta_como_falha():
    b = brutos(fech=[["1", "A-1", "M", "UTI", "CORRETIVA", "01/10/2026", "02/10/2026"],
                     ["2", "A-1", "M", "UTI", "CORRETIVA", "05/10/2026", "06/10/2026"]],
               ativ=[["2", "ocorrenciasolucionada", "05/10/2026 08:00", "X", "", "ERRO OPERACIONAL", "", ""]])
    p = I.preparar(b, REGRAS, CFG)
    assert p["os"].set_index("os")["falha"].to_dict() == {"1": True, "2": False}


def test_relatorio_para_ia_so_tem_dados():
    from painel.relatorio_ia import relatorio_ia
    b = brutos(fech=[["1", "A-1", "M - Y (F)", "UTI", "CORRETIVA", "01/10/2026", "02/10/2026"]],
               abertas=[["9", "Z-1", "M", "UTI", "CORRETIVA", "01/11/2026", "2026-11-25T09:00:00"]],
               equip=[["A-1", "M", "Y", "F", "UTI", "ALTA", "SIM", "NÃO"]])
    p = I.preparar(b, REGRAS, CFG)
    kpis, rankings = I.calcular(p, ["2026-09", "2026-10"], CFG)
    rk = pd.DataFrame([{"referencia": r, "ranking": n, "dados": df.to_json(orient="records", force_ascii=False)}
                       for r, g in rankings.items() for n, df in g.items()])
    md = relatorio_ia(kpis, rk, "2026-10", p["corte"] - pd.Timedelta(days=1), CFG).decode()
    for secao in ("## Indicadores do mês", "## Série mensal", "## Modelos", "## Definições", "MTTR"):
        assert secao in md
    for palavra in ("recomend", "sugest", "deveria", "ruim"):
        assert palavra not in md.lower()

"""Testes do pós-processamento com XMLs inventados (nenhum dado de cliente)."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pos_processamento as pp  # noqa: E402

EMPRESA = "11222333000181"
TERCEIRO = "44555666000199"


def chave(cnpj_emit=EMPRESA, numero=1):
    base = f"35{2611}{cnpj_emit}55001{numero:09d}1{12345678:08d}"
    return base + str(pp.dv_chave(base))


def nota(cnpj_emit=EMPRESA, dest=TERCEIRO, tp_nf="1", numero=1, valor="10.00",
         data="2026-11-03", cstat="100"):
    ch = chave(cnpj_emit, numero)
    prot = "" if cstat is None else (
        f'<protNFe versao="4.00"><infProt><chNFe>{ch}</chNFe><cStat>{cstat}</cStat></infProt></protNFe>')
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe><infNFe Id="NFe{ch}" versao="4.00">
<ide><mod>55</mod><serie>1</serie><nNF>{numero}</nNF><dhEmi>{data}T10:00:00-03:00</dhEmi><tpNF>{tp_nf}</tpNF></ide>
<emit><CNPJ>{cnpj_emit}</CNPJ></emit><dest><CNPJ>{dest}</CNPJ></dest>
<total><ICMSTot><vNF>{valor}</vNF></ICMSTot></total></infNFe></NFe>{prot}</nfeProc>""".encode()


def evento(ch, tp="110111", seq="1", autor=None, cstat="135", data="2026-11-05"):
    autor = autor or ch[6:20]
    ret = "" if cstat is None else (
        f'<retEvento versao="1.00"><infEvento><cStat>{cstat}</cStat></infEvento></retEvento>')
    return f"""<procEventoNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.00"><evento><infEvento>
<CNPJ>{autor}</CNPJ><chNFe>{ch}</chNFe><dhEvento>{data}T09:00:00-03:00</dhEvento>
<tpEvento>{tp}</tpEvento><nSeqEvento>{seq}</nSeqEvento></infEvento></evento>{ret}</procEventoNFe>""".encode()


def chave_cte(cnpj_emit=TERCEIRO, numero=1, modelo="57"):
    base = f"35{2611}{cnpj_emit}{modelo}001{numero:09d}1{12345678:08d}"
    return base + str(pp.dv_chave(base))


def cte(cnpj_emit=TERCEIRO, rem=EMPRESA, toma4=None, numero=1, valor="50.00",
        data="2026-11-16", cstat="100", mod="57"):
    """CT-e como os que vieram da tela do Domínio: a empresa como remetente, destinatário com CPF."""
    ch = chave_cte(cnpj_emit, numero)
    toma = (f"<toma4><toma>4</toma><CNPJ>{toma4}</CNPJ></toma4>" if toma4
            else "<toma3><toma>0</toma></toma3>")
    prot = "" if cstat is None else (
        f'<protCTe versao="4.00"><infProt><chCTe>{ch}</chCTe><cStat>{cstat}</cStat></infProt></protCTe>')
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<cteProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"><CTe><infCte Id="CTe{ch}" versao="4.00">
<ide><mod>{mod}</mod><serie>1</serie><nCT>{numero}</nCT><dhEmi>{data}T10:00:00-03:00</dhEmi>{toma}</ide>
<emit><CNPJ>{cnpj_emit}</CNPJ></emit><rem><CNPJ>{rem}</CNPJ></rem><dest><CPF>12345678909</CPF></dest>
<vPrest><vTPrest>{valor}</vTPrest></vPrest></infCte></CTe>{prot}</cteProc>""".encode()


def cte_os(cnpj_emit=TERCEIRO, toma=EMPRESA, numero=1):
    ch = chave_cte(cnpj_emit, numero, modelo="67")
    return f"""<cteOSProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"><CTeOS versao="4.00">
<infCte Id="CTe{ch}" versao="4.00"><ide><mod>67</mod><serie>1</serie><nCT>{numero}</nCT>
<dhEmi>2026-11-16T10:00:00-03:00</dhEmi></ide><emit><CNPJ>{cnpj_emit}</CNPJ></emit>
<toma><CNPJ>{toma}</CNPJ></toma><vPrest><vTPrest>9.00</vTPrest></vPrest></infCte></CTeOS>
<protCTe versao="4.00"><infProt><cStat>100</cStat></infProt></protCTe></cteOSProc>""".encode()


def evento_cte(ch, tp="110111", seq="1", autor=None, cstat="135", data="2026-11-20"):
    autor = autor or ch[6:20]
    ret = "" if cstat is None else (
        f'<retEventoCTe versao="4.00"><infEvento><cStat>{cstat}</cStat></infEvento></retEventoCTe>')
    return f"""<procEventoCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"><eventoCTe versao="4.00">
<infEvento><CNPJ>{autor}</CNPJ><chCTe>{ch}</chCTe><dhEvento>{data}T09:00:00-03:00</dhEvento>
<tpEvento>{tp}</tpEvento><nSeqEvento>{seq}</nSeqEvento></infEvento></eventoCTe>{ret}</procEventoCTe>""".encode()


def chave_nfse(cnpj_prest=TERCEIRO, numero=1):
    """Chave nacional: município (7), ambiente, tipo de inscrição, CNPJ (14), número (13), AAMM, código (9), DV."""
    base = f"3550308" "1" "2" f"{cnpj_prest}{numero:013d}2611{123456789:09d}"
    return base + str(pp.dv_chave(base))


def nfse(prest=TERCEIRO, toma=EMPRESA, numero=1, valor="100.00", data="2026-11-03", compet=None,
         proc=None, cstat="100", interm=None):
    """NFS-e do padrão nacional como as que vieram do Domínio (Padrão Nacional, 16/12)."""
    ch = chave_nfse(prest, numero)
    situacao = "" if cstat is None else f"<cStat>{cstat}</cStat>"
    tomador = f"<toma><CNPJ>{toma}</CNPJ></toma>" if toma else ""
    intermediario = f"<interm><CNPJ>{interm}</CNPJ></interm>" if interm else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01"><infNFSe Id="NFS{ch}">
<nNFSe>{numero}</nNFSe>{situacao}<dhProc>{proc or data}T11:00:00-03:00</dhProc>
<emit><CNPJ>{prest}</CNPJ></emit><valores><vLiq>{valor}</vLiq></valores>
<DPS versao="1.01"><infDPS Id="DPS{ch[:42]}"><tpAmb>1</tpAmb><dhEmi>{data}T10:00:00-03:00</dhEmi>
<serie>1</serie><nDPS>{numero}</nDPS><dCompet>{compet or data}</dCompet><tpEmit>1</tpEmit>
<prest><CNPJ>{prest}</CNPJ></prest>{tomador}{intermediario}
<valores><vServPrest><vServ>{valor}</vServ></vServPrest></valores></infDPS></DPS></infNFSe></NFSe>""".encode()


def evento_nfse(ch=None, autor="46395000000139", seq="001", proc="2026-11-25", codigo="101101"):
    """Cancelamento de NFS-e nacional como o 1º que veio do Domínio (644, 16/12): sem cStat."""
    ch = ch or chave_nfse()
    processado = f"<dhProc>{proc}T00:00:00-03:00</dhProc>" if proc else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<evento xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01"><infEvento Id="EVT{ch}{codigo}{seq}">
<verAplic>1.8.0</verAplic><ambGer>1</ambGer><nSeqEvento>{seq}</nSeqEvento>{processado}<nDFSe>10943</nDFSe>
<pedRegEvento versao="1.01"><infPedReg Id="PRE{ch}{codigo}"><tpAmb>1</tpAmb><verAplic>1.8.0</verAplic>
<dhEvento>2026-11-25T00:00:00-03:00</dhEvento><CNPJAutor>{autor}</CNPJAutor><chNFSe>{ch}</chNFSe>
<e{codigo}><xDesc>Cancelamento de NFS-e</xDesc><cMotivo>9</cMotivo><xMotivo>Cancelamento de NFS-e</xMotivo></e{codigo}>
</infPedReg></pedRegEvento></infEvento></evento>""".encode()


class TestValidar(unittest.TestCase):
    def test_nota_valida(self):
        d = pp.validar(nota())
        self.assertEqual((d.tipo, d.modelo, d.numero, d.tp_nf, d.valor_total, d.cstat),
                         ("NFE", "55", "1", "1", "10.00", "100"))

    def test_evento_de_cancelamento(self):
        d = pp.validar(evento(chave()))
        self.assertEqual((d.tipo, d.tipo_evento, d.seq_evento, d.cnpj_autor, d.cstat),
                         ("EVENTO", "110111", "1", EMPRESA, "135"))

    def test_mal_formado(self):
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(b"<nfeProc><NFe>")

    def test_entidade_externa_bloqueada(self):
        xml = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(xml)

    def test_dv_errado(self):
        ruim = nota().replace(chave().encode(), (chave()[:43] + str((int(chave()[43]) + 1) % 10)).encode())
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(ruim)

    def test_outro_documento(self):
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(b'<CompNfse xmlns="http://www.abrasf.org.br/nfse.xsd"/>')
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(b'<cteProc xmlns="http://www.portalfiscal.inf.br/cte"/>')   # CT-e vazio


class TestValidarCte(unittest.TestCase):
    def test_cte(self):
        d = pp.validar(cte())
        self.assertEqual((d.tipo, d.chave, d.modelo, d.numero, d.valor_total, d.cstat, d.data[:10]),
                         ("CTE", chave_cte(), "57", "1", "50.00", "100", "2026-11-16"))
        self.assertEqual((d.cnpj_emitente, d.doc_destinatario), (TERCEIRO, "12345678909"))
        self.assertEqual(d.participantes, ("11222333000181", "12345678909"))
        self.assertEqual((d.chave_dedupe, d.familia), ("CTE", "cte"))
        self.assertEqual(pp.validar(nota()).familia, "nfe")

    def test_tomador_de_fora(self):
        d = pp.validar(cte(rem="99888777000166", toma4=EMPRESA))
        self.assertIn(EMPRESA, d.participantes)

    def test_cte_os(self):
        d = pp.validar(cte_os())
        self.assertEqual((d.tipo, d.modelo, d.doc_destinatario), ("CTE", "67", EMPRESA))

    def test_cancelamento_de_cte(self):
        d = pp.validar(evento_cte(chave_cte(), autor=TERCEIRO))
        self.assertEqual((d.tipo, d.modelo, d.tipo_evento, d.seq_evento, d.cnpj_autor, d.cstat),
                         ("EVENTO", "57", "110111", "1", TERCEIRO, "135"))
        self.assertEqual((d.chave_dedupe, d.familia), ("110111_1", "cte"))
        self.assertEqual(pp.validar(evento(chave())).familia, "nfe")

    def test_modelo_que_nao_bate_com_a_chave(self):
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(cte(mod="55"))

    def test_dv_errado(self):
        ch = chave_cte()
        ruim = cte().replace(ch.encode(), (ch[:43] + str((int(ch[43]) + 1) % 10)).encode())
        with self.assertRaises(pp.XmlInvalido):
            pp.validar(ruim)


class TestValidarNfse(unittest.TestCase):
    def test_nfse(self):
        d = pp.validar(nfse(compet="2026-11-01", proc="2026-11-04"))
        self.assertEqual((d.tipo, d.chave, d.modelo, d.numero, d.serie, d.valor_total, d.cstat, d.data[:10]),
                         ("NFSE", chave_nfse(), "NFSE", "1", "1", "100.00", "100", "2026-11-03"))
        self.assertEqual((d.cnpj_emitente, d.doc_destinatario, d.participantes), (TERCEIRO, EMPRESA,
                                                                                  (EMPRESA, TERCEIRO)))
        self.assertEqual((d.chave_dedupe, d.familia, d.tem_protocolo), ("NFSE", "nfse", True))
        self.assertEqual(d.datas_extras, ("2026-11-01", "2026-11-04T11:00:00-03:00"))
        self.assertEqual(len(d.chave), 50)

    def test_dv_errado(self):
        ch = chave_nfse()
        ruim = nfse().replace(ch.encode(), (ch[:49] + str((int(ch[49]) + 1) % 10)).encode())
        with self.assertRaisesRegex(pp.XmlInvalido, "dígito"):
            pp.validar(ruim)

    def test_chave_de_44_digitos_nao_e_nfse(self):
        with self.assertRaisesRegex(pp.XmlInvalido, "chave"):
            pp.validar(nfse().replace(f'Id="NFS{chave_nfse()}"'.encode(), f'Id="NFS{chave()}"'.encode()))

    def test_sem_dps_ou_sem_prestador(self):
        sem_dps = b'<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe Id="NFS' + chave_nfse().encode() + \
            b'"><cStat>100</cStat></infNFSe></NFSe>'
        with self.assertRaisesRegex(pp.XmlInvalido, "DPS"):
            pp.validar(sem_dps)
        sem_prest = nfse().replace(f"<prest><CNPJ>{TERCEIRO}</CNPJ></prest>".encode(), b"").replace(
            f"<emit><CNPJ>{TERCEIRO}</CNPJ></emit>".encode(), b"")
        with self.assertRaisesRegex(pp.XmlInvalido, "prestador"):
            pp.validar(sem_prest)

    def test_abrasf_e_raiz_desconhecida_nao_sao_aceitos(self):
        with self.assertRaisesRegex(pp.XmlInvalido, "CompNfse"):
            pp.validar(b'<CompNfse xmlns="http://www.abrasf.org.br/nfse.xsd"/>')    # Padrão API
        with self.assertRaisesRegex(pp.XmlInvalido, "raiz 'outra'.*sem amostra"):
            pp.validar(b'<outra xmlns="http://www.sped.fazenda.gov.br/nfse"/>')
        with self.assertRaisesRegex(pp.XmlInvalido, "sem infEvento"):
            pp.validar(b'<evento xmlns="http://www.sped.fazenda.gov.br/nfse"/>')

    def test_cancelamento_de_nfse(self):
        d = pp.validar(evento_nfse())
        self.assertEqual((d.tipo, d.chave, d.modelo, d.tipo_evento, d.seq_evento, d.cnpj_autor, d.familia),
                         ("EVENTO", chave_nfse(), "NFSE", "101101", "1", "46395000000139", "nfse"))
        self.assertEqual((d.cnpj_emitente, d.tem_protocolo, d.data[:10]), (TERCEIRO, True, "2026-11-25"))
        self.assertEqual(d.chave_dedupe, "101101_1")
        self.assertEqual(pp.classificar(d, EMPRESA), "EVENTO")
        self.assertEqual(pp.avisos(d, "EVENTO", "2026-11", "canceladas", "nfse"), [])
        sem_proc = pp.validar(evento_nfse(proc=None))
        self.assertEqual(pp.avisos(sem_proc, "EVENTO", "2026-11"), ["evento de NFS-e sem processamento (dhProc)"])

    def test_cancelamento_de_nfse_invalido(self):
        with self.assertRaisesRegex(pp.XmlInvalido, "dígito"):
            pp.validar(evento_nfse(chave_nfse()[:-1] + "0" if chave_nfse()[-1] != "0" else chave_nfse()[:-1] + "1"))
        sem_codigo = evento_nfse().replace(b"<e101101>", b"<x>").replace(b"</e101101>", b"</x>")
        with self.assertRaisesRegex(pp.XmlInvalido, "código do evento"):
            pp.validar(sem_codigo)


class TestClassificar(unittest.TestCase):
    def c(self, xml):
        return pp.classificar(pp.validar(xml), EMPRESA)

    def test_saida(self):
        self.assertEqual(self.c(nota(tp_nf="1")), "SAIDA")

    def test_entrada_propria(self):
        self.assertEqual(self.c(nota(tp_nf="0")), "ENTRADA")

    def test_entrada_de_terceiro(self):
        self.assertEqual(self.c(nota(cnpj_emit=TERCEIRO, dest=EMPRESA, tp_nf="1")), "ENTRADA")

    def test_mistura_de_empresas(self):
        self.assertIsNone(self.c(nota(cnpj_emit=TERCEIRO, dest="99888777000166")))

    def test_cancelamento(self):
        self.assertEqual(self.c(evento(chave())), "EVENTO")

    def test_cte_emitido_pela_empresa_e_saida(self):
        self.assertEqual(self.c(cte(cnpj_emit=EMPRESA, rem=TERCEIRO)), "SAIDA")

    def test_cte_com_a_empresa_de_remetente_e_entrada(self):
        self.assertEqual(self.c(cte()), "ENTRADA")

    def test_cte_com_a_empresa_so_de_tomadora_e_entrada(self):
        self.assertEqual(self.c(cte(rem="99888777000166", toma4=EMPRESA)), "ENTRADA")

    def test_cte_sem_a_empresa(self):
        self.assertIsNone(self.c(cte(rem="99888777000166")))

    def test_cancelamento_de_cte(self):
        self.assertEqual(self.c(evento_cte(chave_cte())), "EVENTO")

    def test_nfse_tomada_e_prestada(self):
        self.assertEqual(self.c(nfse()), "ENTRADA")
        self.assertEqual(self.c(nfse(prest=EMPRESA, toma=TERCEIRO)), "SAIDA")
        self.assertEqual(self.c(nfse(prest=EMPRESA, toma=None)), "SAIDA")

    def test_nfse_so_de_intermediaria_fica_de_fora(self):
        d = pp.validar(nfse(toma="99888777000166", interm=EMPRESA))
        self.assertIn(EMPRESA, d.participantes)
        self.assertIsNone(pp.classificar(d, EMPRESA))


class TestAvisos(unittest.TestCase):
    def a(self, xml, direcao="SAIDA", tela=None, documento=None):
        return " | ".join(pp.avisos(pp.validar(xml), direcao, "2026-11", tela, documento))

    def test_nota_normal_sem_aviso(self):
        self.assertEqual(self.a(nota()), "")

    def test_sem_protocolo(self):
        self.assertIn("sem protocolo", self.a(nota(cstat=None)))

    def test_nota_nao_autorizada(self):
        self.assertIn("situação 110", self.a(nota(cstat="110")))

    def test_direcao_da_tela_diferente(self):
        self.assertIn("exportada como entradas", self.a(nota(), "SAIDA", "entradas"))

    def test_fora_da_competencia(self):
        self.assertIn("fora da competência", self.a(nota(data="2026-10-31")))

    def test_cte_normal_sem_aviso(self):
        self.assertEqual(self.a(cte(), "ENTRADA", "entradas", "cte"), "")

    def test_cte_fora_da_competencia_e_nao_autorizado(self):
        texto = self.a(cte(data="2026-12-01", cstat="110"), "ENTRADA")
        self.assertIn("fora da competência", texto)
        self.assertIn("situação 110", texto)

    def test_documento_de_outra_tela(self):
        self.assertIn("tela de CT-e, mas é NF-e", self.a(nota(), documento="cte"))
        self.assertIn("tela de NF-e, mas é CT-e", self.a(cte(), "ENTRADA", documento="nfe"))
        self.assertIn("tela de NF-e, mas é CT-e", self.a(evento_cte(chave_cte()), "EVENTO", documento="nfe"))
        self.assertEqual(self.a(evento_cte(chave_cte()), "EVENTO", documento="cte"), "")


class TestAvisosNfse(unittest.TestCase):
    def test_nfse_normal_sem_aviso(self):
        for cstat in ("100", "107"):                   # 107 apareceu em 2 das 9 da LevData (16/12)
            d = pp.validar(nfse(cstat=cstat))
            self.assertEqual(pp.avisos(d, "ENTRADA", "2026-11", "entradas", "nfse"), [])

    def test_nfse_sem_situacao_e_fora_da_competencia(self):
        d = pp.validar(nfse(cstat=None, data="2026-10-31"))
        self.assertEqual(pp.avisos(d, "ENTRADA", "2026-11"),
                         ["NFS-e sem situação (cStat)", "emitida em 2026-10, fora da competência 2026-11"])

    def test_nfse_na_tela_de_nfe(self):
        d = pp.validar(nfse())
        self.assertIn("exportada na tela de NF-e, mas é NFS-e", pp.avisos(d, "ENTRADA", "2026-11", None, "nfe"))


class TestStatusLote(unittest.TestCase):
    def test_regras(self):
        self.assertEqual(pp.status_do_lote(58, 58), "ok")
        self.assertEqual(pp.status_do_lote(0, 0), "ok")              # dia sem notas
        self.assertEqual(pp.status_do_lote(57, 58), "conferencia")
        self.assertEqual(pp.status_do_lote(0, 58), "incompleto")
        self.assertEqual(pp.status_do_lote(5, None), "nao_conferido")


class TestLote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.saida = self.tmp / "saida"

    def zip_(self, nome, arquivos):
        z = self.tmp / nome
        with zipfile.ZipFile(z, "w") as f:
            for n, conteudo in arquivos.items():
                f.writestr(n, conteudo)
        return z

    def processar(self, entrada, cnpj=EMPRESA, **kw):
        return pp.processar_lote(entrada, cnpj, "2026-11", self.saida, **kw)

    def organizado(self, *partes):
        return self.saida / "organizado" / EMPRESA / "2026-11" / "55" / Path(*partes)

    def test_organiza_e_tira_repetidas(self):
        lote = self.zip_("l1.zip", {"a.xml": nota(numero=1), "b.xml": nota(numero=2, tp_nf="0")})
        m1 = self.processar(lote)
        self.assertEqual(m1["resumo"]["ok"], 2)
        self.assertTrue(self.organizado("SAIDA", f"{chave(numero=1)}.xml").exists())
        self.assertTrue((self.saida / "manifestos" / f"{m1['lote_id']}.csv").exists())
        m2 = self.processar(lote)                       # mesmo lote de novo
        self.assertEqual((m2["resumo"]["ok"], m2["resumo"]["duplicado"]), (0, 2))

    def test_mesma_chave_conteudo_diferente_vai_para_conferencia(self):
        self.processar(self.zip_("l1.zip", {"a.xml": nota(numero=1)}))
        m = self.processar(self.zip_("l2.zip", {"a.xml": nota(numero=1, valor="99.00")}))
        self.assertEqual(m["resumo"]["quarentena"], 1)
        self.assertIn("conferir", m["itens"][0]["erro"])

    def test_eventos_diferentes_da_mesma_nota_ficam(self):
        ch = chave()
        m = self.processar(self.zip_("l.zip", {"e1.xml": evento(ch, "110111"), "e2.xml": evento(ch, "110110")}))
        self.assertEqual(m["resumo"]["por_direcao"]["EVENTO"], 2)

    def test_cancelada_vai_para_eventos(self):
        m = self.processar(self.zip_("c.zip", {"c.xml": evento(chave())}), direcao_tela="canceladas")
        self.assertEqual((m["resumo"]["ok"], m["itens"][0]["aviso"]), (1, ""))
        self.assertTrue(self.organizado("EVENTOS", f"{chave()}_110111_1.xml").exists())

    def test_cancelada_no_mes_seguinte_fica_no_mes_da_nota(self):
        self.processar(self.zip_("c.zip", {"c.xml": evento(chave(), data="2026-12-01")}))
        self.assertTrue(self.organizado("EVENTOS", f"{chave()}_110111_1.xml").exists())

    def test_evento_de_nota_desconhecida_ganha_aviso(self):
        ch = chave(cnpj_emit=TERCEIRO)
        m = self.processar(self.zip_("c.zip", {"c.xml": evento(ch, autor=TERCEIRO)}))
        self.assertIn("não está no índice", m["itens"][0]["aviso"])

    def test_lote_de_cte(self):
        ch_saida = chave_cte(cnpj_emit=EMPRESA, numero=2)
        lote = self.zip_("cte_entradas.zip", {
            "a.xml": cte(), "b.xml": cte(cnpj_emit=EMPRESA, rem=TERCEIRO, numero=2),
            "c.xml": evento_cte(chave_cte(), autor=TERCEIRO)})
        m = self.processar(lote, documento="cte", contagem_catalogo=3)
        self.assertEqual((m["fonte"], m["status_lote"]), ("Domínio Importação API CT-e", "ok"))
        self.assertEqual(m["resumo"]["por_direcao"], {"ENTRADA": 1, "SAIDA": 1, "EVENTO": 1})
        self.assertEqual([i["aviso"] for i in m["itens"]], ["", "", ""])   # o CT-e do evento já está no índice
        base = self.saida / "organizado" / EMPRESA / "2026-11" / "57"
        self.assertTrue((base / "ENTRADA" / f"{chave_cte()}.xml").exists())
        self.assertTrue((base / "SAIDA" / f"{ch_saida}.xml").exists())
        self.assertTrue((base / "EVENTOS" / f"{chave_cte()}_110111_1.xml").exists())
        con = sqlite3.connect(self.saida / "indice.sqlite")
        tipos = sorted(t for (t,) in con.execute("SELECT tipo FROM docs"))
        con.close()
        self.assertEqual(tipos, ["110111_1", "CTE", "CTE"])
        self.assertEqual(self.processar(lote, documento="cte")["resumo"]["duplicado"], 3)
        self.assertEqual(pp.verificar(self.saida)["problemas"], [])

    def test_nfe_e_cte_da_mesma_empresa_nao_se_misturam(self):
        self.processar(self.zip_("n.zip", {"a.xml": nota()}))
        m = self.processar(self.zip_("c.zip", {"a.xml": cte(cnpj_emit=EMPRESA, rem=TERCEIRO)}), documento="cte")
        self.assertEqual(m["resumo"]["ok"], 1)
        self.assertTrue(self.organizado("SAIDA", f"{chave()}.xml").exists())

    def test_cte_sem_a_empresa_vai_para_quarentena(self):
        m = self.processar(self.zip_("c.zip", {"a.xml": cte(rem="99888777000166")}), documento="cte")
        self.assertEqual(m["resumo"]["quarentena"], 1)

    def test_documento_invalido(self):
        with self.assertRaises(ValueError):
            self.processar(self.zip_("c.zip", {"a.xml": cte()}), documento="nfcom")

    def test_lote_de_nfse(self):
        lote = self.zip_("nfse_entradas.zip", {
            "a.xml": nfse(numero=1), "b.xml": nfse(numero=2, cstat="107"),
            "c.xml": nfse(prest=EMPRESA, toma=TERCEIRO, numero=3)})
        m = self.processar(lote, documento="nfse", direcao_tela="entradas")
        self.assertEqual(m["fonte"], "Domínio Importação API NFS-e")
        self.assertEqual(m["resumo"]["por_direcao"], {"ENTRADA": 2, "SAIDA": 1, "EVENTO": 0})
        self.assertEqual([i["aviso"] for i in m["itens"]],
                         ["", "", "exportada como entradas, mas o conteúdo diz SAIDA"])
        base = self.saida / "organizado" / EMPRESA / "2026-11" / "NFSE"
        self.assertTrue((base / "ENTRADA" / f"{chave_nfse(numero=1)}.xml").exists())
        self.assertTrue((base / "SAIDA" / f"{chave_nfse(EMPRESA, 3)}.xml").exists())
        con = sqlite3.connect(self.saida / "indice.sqlite")
        tipos = sorted(t for (t,) in con.execute("SELECT tipo FROM docs"))
        con.close()
        self.assertEqual(tipos, ["NFSE", "NFSE", "NFSE"])
        self.assertEqual(self.processar(lote, documento="nfse")["resumo"]["duplicado"], 3)
        self.assertEqual(pp.verificar(self.saida)["problemas"], [])

    def test_cancelamento_de_nfse_fica_junto_da_nota(self):
        self.processar(self.zip_("nfse_entradas.zip", {"a.xml": nfse(numero=1)}), documento="nfse",
                       direcao_tela="entradas")
        m = self.processar(self.zip_("nfse_canceladas.zip", {"a-Canc.xml": evento_nfse(chave_nfse(numero=1))}),
                           documento="nfse", direcao_tela="canceladas")
        self.assertEqual(m["resumo"]["por_direcao"], {"ENTRADA": 0, "SAIDA": 0, "EVENTO": 1})
        self.assertEqual([i["aviso"] for i in m["itens"]], [""])      # a nota é conhecida: sem aviso
        destino = (self.saida / "organizado" / EMPRESA / "2026-11" / "NFSE" / "EVENTOS"
                   / f"{chave_nfse(numero=1)}_101101_1.xml")
        self.assertEqual(destino.read_bytes(), evento_nfse(chave_nfse(numero=1)))
        self.assertEqual(pp.verificar(self.saida)["problemas"], [])
        sozinho = self.processar(self.zip_("c2.zip", {"b-Canc.xml": evento_nfse(chave_nfse(numero=7))}),
                                 documento="nfse", direcao_tela="canceladas")
        self.assertEqual([i["aviso"] for i in sozinho["itens"]],
                         ["evento de nota que não é da empresa e não está no índice"])

    def test_nfse_de_outra_empresa_vai_para_quarentena(self):
        m = self.processar(self.zip_("s.zip", {"a.xml": nfse(toma="99888777000166")}), documento="nfse")
        self.assertEqual(m["resumo"]["quarentena"], 1)

    def test_mesma_nota_em_duas_empresas(self):
        lote = self.zip_("l.zip", {"a.xml": nota()})          # EMPRESA vende para TERCEIRO
        m1 = self.processar(lote, EMPRESA)
        m2 = self.processar(lote, TERCEIRO)
        self.assertEqual((m1["itens"][0]["direcao"], m1["itens"][0]["status"]), ("SAIDA", "ok"))
        self.assertEqual((m2["itens"][0]["direcao"], m2["itens"][0]["status"]), ("ENTRADA", "ok"))
        self.assertTrue((self.saida / "organizado" / TERCEIRO / "2026-11" / "55" / "ENTRADA"
                         / f"{chave()}.xml").exists())

    def test_contagem_do_catalogo(self):
        lote = self.zip_("l.zip", {"a.xml": nota(numero=1), "b.xml": nota(numero=2)})
        m = self.processar(lote, contagem_catalogo=3)
        self.assertEqual((m["status_lote"], m["pode_enviar"]), ("conferencia", False))
        m = self.processar(lote, contagem_catalogo=2)
        self.assertEqual((m["status_lote"], m["pode_enviar"]), ("ok", True))

    def test_exportacao_vazia_fica_incompleta(self):
        vazia = self.tmp / "vazia"
        vazia.mkdir()
        m = self.processar(vazia, contagem_catalogo=5)
        self.assertEqual((m["status_lote"], m["pode_enviar"]), ("incompleto", False))

    def test_lote_id_repetido_e_recusado(self):
        lote = self.zip_("l.zip", {"a.xml": nota()})
        self.processar(lote, lote_id="x1")
        with self.assertRaises(pp.LoteInvalido):
            self.processar(lote, lote_id="x1")

    def test_nome_inseguro_no_zip(self):
        m = self.processar(self.zip_("l.zip", {"../fora.xml": nota()}))
        self.assertEqual(m["resumo"]["quarentena"], 1)
        self.assertFalse((self.tmp / "fora.xml").exists())

    def test_zip_corrompido(self):
        ruim = self.tmp / "ruim.zip"
        ruim.write_bytes(b"nao sou zip")
        with self.assertRaises(pp.LoteInvalido):
            self.processar(ruim)

    def test_log_uma_linha_json_por_evento_sem_valores(self):
        self.processar(self.zip_("l.zip", {"a.xml": nota(valor="1234.56"), "x.xml": b"lixo"}),
                       execucao_id="exec1", contagem_catalogo=2)
        linhas = [json.loads(l) for l in
                  (self.saida / "logs" / "pos_processamento.jsonl").read_text().splitlines()]
        passos = [(l["passo"], l["status"]) for l in linhas]
        self.assertIn(("lote", "inicio"), passos)
        self.assertIn(("validar", "quarentena"), passos)
        self.assertIn(("conferir_contagem", "ok"), passos)
        self.assertEqual(passos[-1], ("lote", "fim"))
        self.assertTrue(all(l["execucao_id"] == "exec1" for l in linhas))
        self.assertNotIn("1234.56", json.dumps(linhas))

    def test_verificar_acha_arquivo_alterado(self):
        self.processar(self.zip_("l.zip", {"a.xml": nota()}))
        self.assertEqual(pp.verificar(self.saida)["problemas"], [])
        arquivo = self.organizado("SAIDA", f"{chave()}.xml")
        arquivo.write_bytes(arquivo.read_bytes() + b" ")
        self.assertIn("hash diferente", " ".join(pp.verificar(self.saida)["problemas"]))

    def test_indice_antigo_e_recusado(self):
        self.saida.mkdir()
        con = sqlite3.connect(self.saida / "indice.sqlite")
        con.execute("CREATE TABLE docs (chave TEXT)")
        con.close()
        with self.assertRaises(pp.LoteInvalido):
            self.processar(self.zip_("l.zip", {"a.xml": nota()}))

    def test_linha_de_comando(self):
        lote = self.zip_("l.zip", {"a.xml": nota()})
        args = ["processar", str(lote), "--cnpj", EMPRESA, "--competencia", "2026-11",
                "--saida", str(self.saida), "--contagem-catalogo", "1", "--direcao-tela", "saidas"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            codigo = pp.main(args)
        self.assertEqual(codigo, 0)
        self.assertTrue(json.loads(out.getvalue())["pode_enviar"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pp.main(["verificar", "--saida", str(self.saida)]), 0)


if __name__ == "__main__":
    unittest.main()

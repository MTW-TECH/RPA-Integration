#!/usr/bin/env python3
"""Recorta as imagens de referência (botões e textos) das fotos do mapeamento.

Roda uma vez (ou quando o Domínio mudar). Lê as fotos de fotos/sessao/, grava os
recortes em referencias/ e a lista em referencias/refs.json. Nenhum recorte tem
dado de cliente: só botões, menus e textos fixos do Domínio/Windows.

    python referencias_gerar.py
"""
import json
from pathlib import Path

from PIL import Image

PASTA = Path(__file__).resolve().parent
FOTOS = PASTA / "fotos" / "sessao"
SAIDA = PASTA / "referencias"

# nome: foto, caixa aproximada (x0, y0, x1, y1), alvos (pontos de clique na mesma foto),
#       variações (outras fotos, mesma caixa), raio de busca
# deslocar=(dx, dy): o recorte sai da caixa deslocada na foto (foto de outra tela, com o mesmo desenho
#       uns px mais abaixo), mas a referência fica na caixa. Variação deslocada: (foto, (dx, dy)).
DEFINICOES = {
    # área de trabalho do Windows
    "desktop_dominio_contabil": dict(foto="155853-abrir.png", caixa=(6, 160, 68, 194),
                                     alvos={"icone": (36, 136)}, variacoes=["155927-clique-36-136-duplo.png"]),
    "explorer_escrita_fiscal": dict(foto="155927-clique-36-136-duplo.png", caixa=(480, 394, 602, 409), raio=60),
    # título da janela do Explorer (só quando ela está ativa: inativa o texto fica cinza claro)
    "explorer_titulo_dominio_contabil": dict(foto="155927-clique-36-136-duplo.png", caixa=(390, 124, 492, 139),
                                             raio=80),
    # login do Domínio
    "login_rotulo_usuario": dict(foto="155937-clique-537-401-duplo.png", caixa=(493, 358, 584, 374),
                                 alvos={"usuario": (674, 365), "senha": (674, 396)}, raio=40),
    "login_ok": dict(foto="155937-clique-537-401-duplo.png", caixa=(601, 452, 667, 468), raio=40),
    "login_erro": dict(foto="145429-depois-ok.png", caixa=(589, 389, 731, 407), raio=40),
    # avisos ao abrir
    "aviso_parametros": dict(foto="145845-clique-743-459.png", caixa=(491, 378, 793, 396), raio=40),
    "aviso_parametros_ok": dict(foto="145845-clique-743-459.png", caixa=(663, 451, 735, 469), raio=40),
    "pergunta_copiar": dict(foto="145836-clique-699-458.png", caixa=(469, 399, 583, 416), raio=40),
    "pergunta_copiar_nao": dict(foto="145836-clique-699-458.png", caixa=(708, 451, 779, 469), raio=40),
    "pergunta_copiar_sim": dict(foto="145836-clique-699-458.png", caixa=(621, 451, 692, 469), raio=40),
    # aviso do plano de energia (apareceu em 14/12): responder Não, sem mudar nada no servidor
    "aviso_energia": dict(foto="081548-aviso-energia.png", caixa=(470, 263, 852, 280), raio=40),
    "aviso_energia_nao": dict(foto="081548-aviso-energia.png", caixa=(791, 351, 859, 366), raio=40),
    "aviso_energia_sim": dict(foto="081548-aviso-energia.png", caixa=(703, 351, 771, 366), raio=40),
    "novidades_fechar": dict(foto="150040-estado-atual.png", caixa=(1046, 713, 1117, 730), raio=20),
    # janela principal
    "dominio_menu": dict(foto="160229-digitar.png", caixa=(112, 43, 362, 64), raio=4),
    "dominio_fechar_x": dict(foto="160229-digitar.png", caixa=(1243, 2, 1265, 20), raio=4),
    "troca_empresa_icone": dict(foto="160229-digitar.png", caixa=(115, 77, 149, 111), raio=4),
    # troca de empresa
    "troca_busca": dict(foto="150120-digitar.png", caixa=(415, 169, 469, 185), raio=40,
                        alvos={"radio_codigo": (438, 199), "campo": (558, 227)}),
    "troca_acessar": dict(foto="150120-digitar.png", caixa=(625, 724, 694, 740), raio=40),
    # menus (Alt+U)
    "menu_importacao": dict(foto="160034-tecla-alt-u.png", caixa=(557, 566, 625, 583), raio=8),
    "menu_exportacao": dict(foto="160034-tecla-alt-u.png", caixa=(557, 588, 625, 605), raio=8),
    "menu_importacao_padrao": dict(foto="160042-clique-591-574.png", caixa=(1019, 596, 1127, 612), raio=8),
    "menu_importacao_api": dict(foto="160050-clique-1072-604.png", caixa=(722, 531, 813, 549), raio=8),
    "menu_nfe": dict(foto="160059-clique-767-540.png", caixa=(1018, 533, 1050, 550), raio=8),
    # janela Importação NF-e API
    "nfe_janela": dict(foto="160229-digitar.png", caixa=(324, 249, 413, 293), raio=40,
                       alvos={"data_inicial": (455, 284)}),
    "nfe_final": dict(foto="160229-digitar.png", caixa=(692, 277, 721, 292), raio=40,
                      alvos={"campo": (768, 284)}),
    # campo Notas: só o texto, por dentro do pontilhado de foco (aparece depois de usar o teclado)
    "nfe_notas_todas": dict(foto="160229-digitar.png", caixa=(428, 306, 460, 319), raio=40, apertar=False,
                            variacoes=["081937-nfe-lembrou-canceladas.png"],    # com foco (azul)
                            alvos={"seta": (811, 312)}),
    # Vivaz (15) veio com "Somente notas que ainda não foram importadas" (14/12)
    "nfe_notas_somente": dict(foto="145932-nfe-notas-somente.png", caixa=(428, 306, 656, 319), raio=40,
                              apertar=False,
                              variacoes=["150641-tecla-Up.png"],                # com foco (azul)
                              alvos={"seta": (811, 312)}),
    # lista aberta do campo Notas: 2 opções; destaque em cima (Somente) ou embaixo (Todas)
    "nfe_lista_notas": dict(foto="150544-clicar-aqui.png", caixa=(425, 324, 821, 350), raio=10,
                            apertar=False, variacoes=["150608-tecla-Down.png"],
                            alvos={"somente": (470, 330), "todas": (440, 343)}),
    "nfe_importar": dict(foto="160229-digitar.png", caixa=(886, 261, 937, 278), raio=40,
                         variacoes=["160242-clicar-aqui.png"]),
    "nfe_exportar": dict(foto="160229-digitar.png", caixa=(885, 324, 939, 342), raio=40,
                         variacoes=["160242-clicar-aqui.png"]),
    "nfe_fechar": dict(foto="160229-digitar.png", caixa=(892, 356, 933, 373), raio=40,
                       variacoes=["160242-clicar-aqui.png"]),
    "nfe_radio_entradas": dict(foto="160229-digitar.png", caixa=(356, 370, 506, 386), raio=40,
                               alvos={"radio": (346, 377)}),
    "nfe_radio_saidas": dict(foto="160229-digitar.png", caixa=(356, 391, 497, 407), raio=40,
                             alvos={"radio": (346, 398)}),
    "nfe_radio_canceladas": dict(foto="160229-digitar.png", caixa=(356, 412, 447, 428), raio=40,
                                 alvos={"radio": (346, 419)}),
    "radio_marcado": dict(foto="160229-digitar.png", caixa=(339, 370, 354, 385), apertar=False, raio=2),
    "nfe_caminho": dict(foto="160229-digitar.png", caixa=(339, 585, 387, 600), raio=40,
                        alvos={"campo": (590, 592)}),
    "exportado_sucesso": dict(foto="160242-clicar-aqui.png", caixa=(562, 389, 756, 407), raio=60),
    "exportado_ok": dict(foto="160242-clicar-aqui.png", caixa=(698, 450, 765, 466), raio=60),
    "aviso_caminho_invalido": dict(foto="151417-clicar-aqui.png", caixa=(515, 383, 801, 412), raio=60),
    # janela Importação de CT-e e CT-e OS API (16/12, empresas 644 e 15): mesmos botões e avisos da NF-e,
    # um pouco mais abaixo; as opções têm outro texto ("CT-e e CT-e OS de entrada"...). Abre em
    # "Somente notas que ainda não foram importadas"; "cancelado" deixa as datas cinza.
    "menu_cte": dict(foto="103356-clicar-aqui.png", caixa=(1018, 621, 1106, 638), raio=8),
    "cte_janela": dict(foto="103405-clicar-aqui.png", caixa=(324, 258, 415, 302), raio=40,
                       alvos={"data_inicial": (431, 293)}),    # começo do campo (no meio o cursor cai no ano)
    "cte_final": dict(foto="103405-clicar-aqui.png", caixa=(692, 286, 724, 301), raio=40,
                      alvos={"campo": (744, 293)}),
    "cte_notas_todas": dict(foto="103508-digitar.png", caixa=(429, 315, 461, 328), raio=40, apertar=False,
                            variacoes=["103452-clique-450-353.png"],          # com foco (azul)
                            alvos={"seta": (813, 321)}),
    "cte_notas_somente": dict(foto="103405-clicar-aqui.png", caixa=(429, 315, 658, 328), raio=40, apertar=False,
                              variacoes=["103851-clique-540-340.png"],        # com foco (azul)
                              alvos={"seta": (813, 321)}),
    "cte_lista_notas": dict(foto="103442-clique-813-321.png", caixa=(426, 333, 823, 360), raio=10,
                            apertar=False, variacoes=["103841-clique-813-321.png"],
                            alvos={"somente": (470, 340), "todas": (440, 353)}),
    "cte_importar": dict(foto="103405-clicar-aqui.png", caixa=(886, 270, 940, 288), raio=40,
                         variacoes=["103508-digitar.png"]),
    "cte_exportar": dict(foto="103405-clicar-aqui.png", caixa=(885, 333, 942, 351), raio=40,
                         variacoes=["103508-digitar.png"]),
    "cte_fechar": dict(foto="103405-clicar-aqui.png", caixa=(892, 365, 936, 383), raio=40,
                       variacoes=["103508-digitar.png"]),
    "cte_radio_entradas": dict(foto="103405-clicar-aqui.png", caixa=(356, 382, 495, 398), raio=40,
                               alvos={"radio": (346, 390)}),
    "cte_radio_saidas": dict(foto="103405-clicar-aqui.png", caixa=(356, 403, 486, 419), raio=40,
                             alvos={"radio": (346, 411)}),
    "cte_radio_canceladas": dict(foto="103405-clicar-aqui.png", caixa=(356, 425, 493, 441), raio=40,
                                 alvos={"radio": (346, 433)}),
    "cte_caminho": dict(foto="103405-clicar-aqui.png", caixa=(337, 578, 389, 594), raio=40,
                        alvos={"campo": (595, 586)}),
    # janela Importação NFS-e API (16/12, LevData 99): mesmos botões e avisos, 1-2 px acima da de CT-e.
    # Tem "Tipo de Arquivo" (Padrão API / Padrão Nacional) e as opções "NFS-e de serviço tomado"
    # (entradas), "prestado" (saídas) e "NFS-e cancelada" (canceladas). As datas não ficam cinza.
    # "Somente" e a lista com o destaque em cima não têm foto na NFS-e: saem das fotos de CT-e
    # (mesmo controle, 2 px mais abaixo lá).
    "menu_nfse": dict(foto="160247-clicar-aqui.png", caixa=(1018, 577, 1062, 595), raio=8),
    "nfse_janela": dict(foto="160303-clicar-aqui.png", caixa=(324, 257, 415, 301), raio=40,
                        alvos={"data_inicial": (431, 292)}),   # começo do campo (no meio o cursor cai no ano)
    "nfse_final": dict(foto="160303-clicar-aqui.png", caixa=(692, 285, 724, 300), raio=40,
                       alvos={"campo": (744, 292)}),
    "nfse_notas_todas": dict(foto="160303-clicar-aqui.png", caixa=(429, 313, 461, 326), raio=40, apertar=False,
                             variacoes=["160335-clicar-aqui.png"],            # com foco (azul)
                             alvos={"seta": (813, 319)}),
    "nfse_notas_somente": dict(foto="103405-clicar-aqui.png", caixa=(429, 313, 658, 326), raio=40, apertar=False,
                               deslocar=(0, 2), variacoes=[("103851-clique-540-340.png", (0, 2))],
                               alvos={"seta": (813, 319)}),
    "nfse_lista_notas": dict(foto="160320-clicar-aqui.png", caixa=(426, 331, 823, 358), raio=10,
                             apertar=False, variacoes=[("103442-clique-813-321.png", (0, 2))],
                             alvos={"somente": (470, 338), "todas": (440, 351)}),
    "nfse_importar": dict(foto="160303-clicar-aqui.png", caixa=(886, 269, 940, 287), raio=40,
                          variacoes=["160422-digitar.png"]),
    "nfse_exportar": dict(foto="160303-clicar-aqui.png", caixa=(885, 332, 942, 350), raio=40,
                          variacoes=["160422-digitar.png"]),
    "nfse_fechar": dict(foto="160303-clicar-aqui.png", caixa=(892, 364, 936, 382), raio=40,
                        variacoes=["160422-digitar.png"]),
    "nfse_tipo_api": dict(foto="160303-clicar-aqui.png", caixa=(349, 382, 430, 397), raio=40,
                          alvos={"radio": (339, 390)}),
    "nfse_tipo_nacional": dict(foto="160303-clicar-aqui.png", caixa=(349, 403, 440, 418), raio=40,
                               alvos={"radio": (339, 411)}),
    "nfse_radio_entradas": dict(foto="160303-clicar-aqui.png", caixa=(349, 470, 480, 486), raio=40,
                                alvos={"radio": (339, 478)}),
    "nfse_radio_saidas": dict(foto="160303-clicar-aqui.png", caixa=(349, 491, 485, 507), raio=40,
                              alvos={"radio": (339, 499)}),
    "nfse_radio_canceladas": dict(foto="160303-clicar-aqui.png", caixa=(349, 512, 445, 528), raio=40,
                                  alvos={"radio": (339, 520)}),
    "nfse_caminho": dict(foto="160303-clicar-aqui.png", caixa=(333, 576, 386, 592), raio=40,
                         alvos={"campo": (590, 586)}),
    # sair do Domínio
    "sair_texto": dict(foto="155232-clicar-aqui.png", caixa=(522, 389, 796, 407), raio=40),
    "sair_ok": dict(foto="155232-clicar-aqui.png", caixa=(654, 450, 721, 465), raio=40),
    # exportação sem nada no período (Vivaz, saídas 01-15/11, 14/12)
    "aviso_sem_arquivos": dict(foto="153229-foto.png", caixa=(530, 386, 790, 408), raio=40),
    "aviso_sem_arquivos_ok": dict(foto="153229-foto.png", caixa=(724, 446, 798, 468), raio=40),
    # Executar (Win+R)
    "executar_titulo": dict(foto="155907-digitar.png", caixa=(42, 546, 94, 563), raio=30,
                            alvos={"campo": (230, 650)}),
    # ícone da janela do comando (cmd) na barra de tarefas: enquanto ele aparece, a janela preta
    # ainda está na frente do Domínio (15/12). Foto só com a barra (o resto apagado).
    "console_barra": dict(foto="142900-console-barra.png", caixa=(648, 768, 678, 790), apertar=False, raio=2),
}


def apertar(img: Image.Image, caixa):
    """Encolhe a caixa até o desenho (o que difere da cor de fundo), com 2 px de margem."""
    recorte = img.crop(caixa).convert("RGB")
    fundo = max(recorte.getcolors(recorte.width * recorte.height))[1]
    px = recorte.load()
    xs, ys = [], []
    for y in range(recorte.height):
        for x in range(recorte.width):
            if max(abs(a - b) for a, b in zip(px[x, y], fundo)) > 40:
                xs.append(x)
                ys.append(y)
    if not xs:
        raise SystemExit(f"caixa vazia: {caixa}")
    x0, y0 = max(min(xs) - 2, 0), max(min(ys) - 2, 0)
    x1, y1 = min(max(xs) + 3, recorte.width), min(max(ys) + 3, recorte.height)
    return caixa[0] + x0, caixa[1] + y0, caixa[0] + x1, caixa[1] + y1


def desloca(caixa, dx, dy):
    x0, y0, x1, y1 = caixa
    return x0 + dx, y0 + dy, x1 + dx, y1 + dy


def mascara_conta(img):
    """(pixels escuros, pixels claros) do recorte, no mesmo corte que o robô usa."""
    h = img.convert("L").histogram()
    escuros = sum(h[:128])
    return escuros, sum(h) - escuros


def main():
    SAIDA.mkdir(exist_ok=True)
    indice = {}
    for nome, d in DEFINICOES.items():
        img = Image.open(FOTOS / d["foto"]).convert("RGB")
        dx, dy = d.get("deslocar", (0, 0))
        caixa = d["caixa"]
        if d.get("apertar", True):
            caixa = desloca(apertar(img, desloca(caixa, dx, dy)), -dx, -dy)
        arquivos = [f"{nome}.png"]
        recorte = img.crop(desloca(caixa, dx, dy))
        recorte.save(SAIDA / arquivos[0])
        claros = mascara_conta(recorte)
        if min(claros) < 12:
            raise SystemExit(f"{nome}: recorte quase sem desenho {claros}; ajuste a caixa")
        for i, foto in enumerate(d.get("variacoes", []), 2):
            foto, (vx, vy) = foto if isinstance(foto, tuple) else (foto, (0, 0))
            arq = f"{nome}@{i}.png"
            Image.open(FOTOS / foto).convert("RGB").crop(desloca(caixa, vx, vy)).save(SAIDA / arq)
            arquivos.append(arq)
        indice[nome] = {"x": caixa[0], "y": caixa[1], "arquivos": arquivos, "raio": d.get("raio", 6),
                        "alvos": {k: [px - caixa[0], py - caixa[1]] for k, (px, py) in d.get("alvos", {}).items()},
                        "origem": d["foto"]}
        if (dx, dy) != (0, 0):                 # na foto de origem o desenho está deslocado
            indice[nome]["deslocar"] = [dx, dy]
        print(f"{nome:34s} {caixa}")
    (SAIDA / "refs.json").write_text(json.dumps(indice, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

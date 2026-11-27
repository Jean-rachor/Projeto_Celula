"""Gera as malhas 3D (.stl) dos componentes da Célula CNC Didática:

1. base_plataforma.stl  -> Base principal (680 x 520 x 25 mm) com base_servo centrada no meio.
2. esteira.stl          -> Esteira transportadora industrial com perfis, roletes e sensores.
3. leitor_rfid.stl      -> Único Leitor RFID posicionado para atender os dois modelos (W12 e W22).
4. estacao_inspecao.stl -> Mesa e pórtico da Estação de Visão Computacional.
5. esp32_cam.stl        -> Módulo ESP32-CAM com lente apontada para a área de captura.
6. cacamba_refugo.stl   -> Lixeira / Container trapezoidal azul de refugo (peças reprovadas).
7. pallet.stl           -> Palete industrial ripado para peças aprovadas.
8. peca_w22_carcaca.stl -> Carcaça de motor W22 (corpo cilíndrico aletado, pés de fixação, caixa de ligação superior e flange).
9. peca_w12_flange.stl  -> Peça distinta W12 (tampa/flange escalonada com abas laterais de fixação e cubo central).
"""
import os
import struct
import math
import numpy as np


def box_facets(x0, x1, y0, y1, z0, z1):
    v = [
        np.array([x0, y0, z0], dtype=np.float32),
        np.array([x1, y0, z0], dtype=np.float32),
        np.array([x1, y1, z0], dtype=np.float32),
        np.array([x0, y1, z0], dtype=np.float32),
        np.array([x0, y0, z1], dtype=np.float32),
        np.array([x1, y0, z1], dtype=np.float32),
        np.array([x1, y1, z1], dtype=np.float32),
        np.array([x0, y1, z1], dtype=np.float32),
    ]
    facets = []

    def quad(i0, i1, i2, i3, n):
        facets.append((n, (v[i0], v[i1], v[i2])))
        facets.append((n, (v[i0], v[i2], v[i3])))

    quad(0, 3, 2, 1, np.array([0, 0, -1], dtype=np.float32))
    quad(4, 5, 6, 7, np.array([0, 0, 1], dtype=np.float32))
    quad(0, 4, 7, 3, np.array([-1, 0, 0], dtype=np.float32))
    quad(1, 2, 6, 5, np.array([1, 0, 0], dtype=np.float32))
    quad(0, 1, 5, 4, np.array([0, -1, 0], dtype=np.float32))
    quad(3, 7, 6, 2, np.array([0, 1, 0], dtype=np.float32))
    return facets


def cylinder_facets(cx, cy, z0, z1, radius, axis="Z", segments=20):
    facets = []
    angles = np.linspace(0, 2 * math.pi, segments + 1)
    for i in range(segments):
        a0, a1 = angles[i], angles[i + 1]
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        if axis == "Z":
            p0_b = np.array([cx + radius * c0, cy + radius * s0, z0], dtype=np.float32)
            p1_b = np.array([cx + radius * c1, cy + radius * s1, z0], dtype=np.float32)
            p0_t = np.array([cx + radius * c0, cy + radius * s0, z1], dtype=np.float32)
            p1_t = np.array([cx + radius * c1, cy + radius * s1, z1], dtype=np.float32)
            cb = np.array([cx, cy, z0], dtype=np.float32)
            ct = np.array([cx, cy, z1], dtype=np.float32)
            n_side = np.array([(c0 + c1) * 0.5, (s0 + s1) * 0.5, 0], dtype=np.float32)
            n_top = np.array([0, 0, 1], dtype=np.float32)
            n_bot = np.array([0, 0, -1], dtype=np.float32)
        elif axis == "Y":
            y0, y1 = z0, z1
            zc = cy
            p0_b = np.array([cx + radius * c0, y0, zc + radius * s0], dtype=np.float32)
            p1_b = np.array([cx + radius * c1, y0, zc + radius * s1], dtype=np.float32)
            p0_t = np.array([cx + radius * c0, y1, zc + radius * s0], dtype=np.float32)
            p1_t = np.array([cx + radius * c1, y1, zc + radius * s1], dtype=np.float32)
            cb = np.array([cx, y0, zc], dtype=np.float32)
            ct = np.array([cx, y1, zc], dtype=np.float32)
            n_side = np.array([(c0 + c1) * 0.5, 0, (s0 + s1) * 0.5], dtype=np.float32)
            n_top = np.array([0, 1, 0], dtype=np.float32)
            n_bot = np.array([0, -1, 0], dtype=np.float32)
        elif axis == "X":
            x0, x1 = z0, z1
            yc, zc = cx, cy
            p0_b = np.array([x0, yc + radius * c0, zc + radius * s0], dtype=np.float32)
            p1_b = np.array([x0, yc + radius * c1, zc + radius * s1], dtype=np.float32)
            p0_t = np.array([x1, yc + radius * c0, zc + radius * s0], dtype=np.float32)
            p1_t = np.array([x1, yc + radius * c1, zc + radius * s1], dtype=np.float32)
            cb = np.array([x0, yc, zc], dtype=np.float32)
            ct = np.array([x1, yc, zc], dtype=np.float32)
            n_side = np.array([0, (c0 + c1) * 0.5, (s0 + s1) * 0.5], dtype=np.float32)
            n_top = np.array([1, 0, 0], dtype=np.float32)
            n_bot = np.array([-1, 0, 0], dtype=np.float32)

        facets.append((n_side, (p0_b, p1_b, p1_t)))
        facets.append((n_side, (p0_b, p1_t, p0_t)))
        facets.append((n_top, (ct, p0_t, p1_t)))
        facets.append((n_bot, (cb, p1_b, p0_b)))
    return facets


def write_stl(path, facets, title="Mesh"):
    with open(path, "wb") as f:
        f.write(title.encode("ascii", errors="ignore").ljust(80, b"\x00"))
        f.write(struct.pack("<I", len(facets)))
        for norm, (v1, v2, v3) in facets:
            f.write(
                struct.pack(
                    "<12fH",
                    norm[0], norm[1], norm[2],
                    v1[0], v1[1], v1[2],
                    v2[0], v2[1], v2[2],
                    v3[0], v3[1], v3[2],
                    0,
                )
            )


def build_base_plataforma():
    """Base de 680 x 520 x 25 mm com base_servo centrada exatamente em (22.81, 51.21)."""
    XC = 22.81
    YC = 51.21
    W = 680.0
    L = 520.0
    H = 25.0
    Z_TOP = 30.236
    Z_BOT = Z_TOP - H

    X0, X1 = XC - W / 2.0, XC + W / 2.0
    Y0, Y1 = YC - L / 2.0, YC + L / 2.0

    facets = []
    facets.extend(box_facets(X0, X1, Y0, Y1, Z_BOT, Z_TOP))

    RW, RH = 6.0, 2.5
    facets.extend(box_facets(X0, X1, Y1 - RW, Y1, Z_TOP, Z_TOP + RH))
    facets.extend(box_facets(X0, X1, Y0, Y0 + RW, Z_TOP, Z_TOP + RH))
    facets.extend(box_facets(X0, X0 + RW, Y0 + RW, Y1 - RW, Z_TOP, Z_TOP + RH))
    facets.extend(box_facets(X1 - RW, X1, Y0 + RW, Y1 - RW, Z_TOP, Z_TOP + RH))

    BS_HALF = 22.7
    LIP = 3.0
    LH = 3.0
    bx0, bx1 = XC - BS_HALF, XC + BS_HALF
    by0, by1 = YC - BS_HALF, YC + BS_HALF
    facets.extend(box_facets(bx0 - LIP, bx0, by0 - LIP, by0 + 10, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx0 - LIP, bx0 + 10, by0 - LIP, by0, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx1, bx1 + LIP, by0 - LIP, by0 + 10, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx1 - 10, bx1 + LIP, by0 - LIP, by0, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx0 - LIP, bx0, by1 - 10, by1 + LIP, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx0 - LIP, bx0 + 10, by1, by1 + LIP, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx1, bx1 + LIP, by1 - 10, by1 + LIP, Z_TOP, Z_TOP + LH))
    facets.extend(box_facets(bx1 - 10, bx1 + LIP, by1, by1 + LIP, Z_TOP, Z_TOP + LH))

    return facets


def build_conveyor():
    """Esteira industrial (comprimento 175 mm em X, largura 46 mm em Y, altura 26 mm em Z)."""
    facets = []
    L = 175.0
    W = 46.0
    H = 26.0
    x0, x1 = 0.0, L
    y0, y1 = -W / 2.0, W / 2.0

    leg_w = 6.0
    for lx in [x0 + 12.0, x1 - 18.0]:
        for ly in [y0 + 2.0, y1 - 2.0 - leg_w]:
            facets.extend(box_facets(lx, lx + leg_w, ly, ly + leg_w, 0.0, H - 6.0))
            facets.extend(box_facets(lx - 2, lx + leg_w + 2, ly - 2, ly + leg_w + 2, 0.0, 2.0))

    rail_t = 3.5
    facets.extend(box_facets(x0, x1, y0, y0 + rail_t, H - 10.0, H + 2.0))
    facets.extend(box_facets(x0, x1, y1 - rail_t, y1, H - 10.0, H + 2.0))
    facets.extend(box_facets(x0 + 4.0, x1 - 4.0, y0 + rail_t, y1 - rail_t, H - 8.0, H))

    for rx in np.linspace(x0 + 6.0, x1 - 6.0, 9):
        facets.extend(cylinder_facets(rx, H - 4.0, y0 + 1.0, y1 - 1.0, 4.2, axis="Y", segments=14))

    facets.extend(box_facets(x0, x0 + 6.0, y0 - 2.0, y1 + 2.0, H, H + 4.5))
    return facets


def build_rfid_reader():
    """Único Leitor RFID posicionado próximo às esteiras para identificar e carregar o setup W12/W22."""
    facets = []
    W = 56.0
    y0, y1 = -W / 2.0, W / 2.0
    facets.extend(box_facets(-12.0, 12.0, y0, y0 + 4.5, 18.0, 58.0))
    facets.extend(box_facets(-12.0, 12.0, y1 - 4.5, y1, 18.0, 58.0))
    facets.extend(box_facets(-18.0, 18.0, y0, y1, 54.0, 62.0))
    facets.extend(box_facets(-14.0, 14.0, y0 + 6.0, y1 - 6.0, 52.0, 64.0))
    return facets


def build_inspection_station():
    """Mesa de Inspeção por Visão Computacional + Suporte da ESP32-CAM."""
    facets = []
    facets.extend(box_facets(-32.0, 32.0, -32.0, 32.0, 0.0, 14.0))
    facets.extend(cylinder_facets(0.0, 0.0, 14.0, 16.5, 20.0, axis="Z", segments=24))
    facets.extend(box_facets(-31.0, -24.0, -6.0, 6.0, 14.0, 95.0))
    facets.extend(box_facets(-31.0, 12.0, -6.0, 6.0, 88.0, 95.0))
    return facets


def build_esp32_cam():
    """Módulo ESP32-CAM detalhado (case + PCB + lente da câmera OV2640 olhando para baixo)."""
    facets = []
    facets.extend(box_facets(-14.0, 14.0, -20.0, 20.0, 80.0, 88.0))
    facets.extend(box_facets(-6.0, 6.0, -6.0, 6.0, 76.0, 80.0))
    facets.extend(cylinder_facets(0.0, 0.0, 72.0, 76.5, 4.5, axis="Z", segments=20))
    facets.extend(box_facets(7.0, 11.0, -3.0, 3.0, 78.5, 80.2))
    return facets


def build_cacamba_refugo():
    """Lixeira / Container azul trapezoidal de refugo (peças reprovadas NOK)."""
    facets = []
    facets.extend(box_facets(-24.0, 24.0, -20.0, 20.0, 0.0, 3.0))

    n_steps = 10
    for i in range(n_steps):
        t0 = i / n_steps
        t1 = (i + 1) / n_steps
        z0 = 3.0 + t0 * 35.0
        z1 = 3.0 + t1 * 35.0
        xm = 24.0 + t1 * 14.0
        ym = 20.0 + t1 * 8.0
        w = 3.2
        facets.extend(box_facets(-xm, xm, -ym, -ym + w, z0, z1))
        facets.extend(box_facets(-xm, xm, ym - w, ym, z0, z1))
        facets.extend(box_facets(-xm, -xm + w, -ym + w, ym - w, z0, z1))
        facets.extend(box_facets(xm - w, xm, -ym + w, ym - w, z0, z1))

    facets.extend(box_facets(-41.0, 41.0, -30.5, -26.0, 36.0, 40.0))
    facets.extend(box_facets(-41.0, 41.0, 26.0, 30.5, 36.0, 40.0))
    facets.extend(box_facets(-41.0, -36.5, -26.0, 26.0, 36.0, 40.0))
    facets.extend(box_facets(36.5, 41.0, -26.0, 26.0, 36.0, 40.0))

    for sx in [-12.0, 12.0]:
        facets.extend(box_facets(sx - 2.0, sx + 2.0, -31.5, -28.0, 24.0, 36.0))
        facets.extend(box_facets(sx - 3.0, sx + 3.0, -33.0, -31.0, 26.0, 31.0))
        facets.extend(box_facets(sx - 2.0, sx + 2.0, 28.0, 31.5, 24.0, 36.0))
        facets.extend(box_facets(sx - 3.0, sx + 3.0, 31.0, 33.0, 26.0, 31.0))

    return facets


def build_pallet():
    """Palete industrial ripado (90 x 72 x 16 mm) para peças aprovadas."""
    facets = []
    W = 90.0
    L = 72.0
    x0, x1 = -W / 2.0, W / 2.0
    y0, y1 = -L / 2.0, L / 2.0

    for yb in [y0, -6.0, y1 - 12.0]:
        facets.extend(box_facets(x0, x1, yb, yb + 12.0, 0.0, 3.0))

    for xb in [x0, -7.0, x1 - 14.0]:
        for yb in [y0, -6.0, y1 - 12.0]:
            facets.extend(box_facets(xb, xb + 14.0, yb, yb + 12.0, 3.0, 12.5))

    for yb in [y0, -6.0, y1 - 12.0]:
        facets.extend(box_facets(x0, x1, yb, yb + 12.0, 10.0, 13.0))

    for xr in np.linspace(x0, x1 - 14.0, 5):
        facets.extend(box_facets(xr, xr + 14.0, y0, y1, 13.0, 16.0))

    return facets


def build_peca_w22_carcaca():
    """Representação visual didática reconhecível como uma CARCAÇA DE MOTOR W22 (não esférica):
    - Corpo cilíndrico horizontal com aletas de refrigeração radiais
    - Pés de fixação inferiores (base da carcaça)
    - Caixa de ligação elétrica no topo da carcaça
    - Flange/bocal dianteiro e mancais
    """
    facets = []
    # Centro da carcaça posicionado em Z=0 para encaixe perfeito na garra
    # 1. Pés inferiores de apoio da carcaça (em Z = -10.5 .. -7.5 mm)
    facets.extend(box_facets(-10.0, 10.0, -11.5, -5.5, -10.5, -7.0))
    facets.extend(box_facets(-10.0, 10.0,  5.5, 11.5, -10.5, -7.0))
    facets.extend(box_facets(-8.0,   8.0, -9.5,  9.5,  -8.5, -5.0))

    # 2. Tambor principal da carcaça cilíndrica (eixo X, raio 9.0 mm, comprimento X = -12..+12 mm)
    facets.extend(cylinder_facets(0.0, 0.0, -12.0, 12.0, 8.8, axis="X", segments=20))

    # 3. Aletas de refrigeração características da carcaça W22 (5 anéis aletados ao longo do corpo)
    for fx in np.linspace(-9.5, 7.5, 5):
        facets.extend(cylinder_facets(0.0, 0.0, fx, fx + 1.4, 10.6, axis="X", segments=20))

    # 4. Caixa de ligação superior (terminal box típica de carcaça W22 no topo +Z)
    facets.extend(box_facets(-5.5, 5.5, -5.5, 5.5, 7.5, 14.2))
    facets.extend(box_facets(-6.2, 6.2, -6.2, 6.2, 13.5, 15.0))

    # 5. Flange dianteiro / alojamento do mancal (+X) e ponta de eixo
    facets.extend(cylinder_facets(0.0, 0.0, 12.0, 14.2, 7.2, axis="X", segments=18))
    facets.extend(cylinder_facets(0.0, 0.0, 14.2, 17.5, 2.8, axis="X", segments=14))

    return facets


def build_peca_w12_flange():
    """Representação visual didática do modelo W12 (distinta da carcaça W22):
    - Tampa/flange prismática-octogonal escalonada com 4 orelhas de fixação,
      rebaixo usinado e colarinho central de rolamento.
    """
    facets = []
    # Base quadrada chanfrada / flange com 4 abas de parafusamento (Z = -9.5 .. -4.5 mm)
    facets.extend(box_facets(-11.5, 11.5, -8.0, 8.0, -9.5, -4.5))
    facets.extend(box_facets(-8.0, 8.0, -11.5, 11.5, -9.5, -4.5))

    # 4 Colunas/bosses nos cantos do flange W12
    for sx in [-8.5, 8.5]:
        for sy in [-8.5, 8.5]:
            facets.extend(cylinder_facets(sx, sy, -9.5, -2.5, 2.8, axis="Z", segments=12))

    # Corpo intermediário cilíndrico escalonado (Z = -4.5 .. +3.5 mm)
    facets.extend(cylinder_facets(0.0, 0.0, -4.5, 3.5, 8.5, axis="Z", segments=20))

    # Torre/cubo central do mancal W12 com nervuras em cruz (Z = +3.5 .. +10.5 mm)
    facets.extend(cylinder_facets(0.0, 0.0, 3.5, 10.5, 5.2, axis="Z", segments=18))
    facets.extend(box_facets(-9.5, 9.5, -1.6, 1.6, -4.5, 6.5))
    facets.extend(box_facets(-1.6, 1.6, -9.5, 9.5, -4.5, 6.5))

    return facets


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    meshes_dir = os.path.join(here, "..", "meshes")

    models = [
        ("base_plataforma.stl", build_base_plataforma(), "Base Plataforma 680x520x25"),
        ("esteira.stl", build_conveyor(), "Esteira Transportadora"),
        ("leitor_rfid.stl", build_rfid_reader(), "Leitor RFID Unico"),
        ("estacao_inspecao.stl", build_inspection_station(), "Estacao Visao Computacional"),
        ("esp32_cam.stl", build_esp32_cam(), "ESP32-CAM Module"),
        ("cacamba_refugo.stl", build_cacamba_refugo(), "Cacamba Refugo NOK"),
        ("pallet.stl", build_pallet(), "Pallet Industrial OK"),
        ("peca_w22_carcaca.stl", build_peca_w22_carcaca(), "Carcaca Motor W22"),
        ("peca_w12_flange.stl", build_peca_w12_flange(), "Peca Flange W12"),
        ("peca_usinada.stl", build_peca_w12_flange(), "Peca Flange W12 Compat"),
    ]

    for fname, facets, title in models:
        out_path = os.path.join(meshes_dir, fname)
        write_stl(out_path, facets, title)
        print(f"Gerado: {fname:22s} ({len(facets):4d} triangulos)")

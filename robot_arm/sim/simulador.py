"""Simulador Didático da Célula CNC Automática (Gêmeo Digital 4-DOF + Fluxograma Interativo).

Fluxo Operacional Didático:
  1. IDENTIFICAR  -> Único Leitor RFID identifica o modelo selecionado (W22 ou W12) e carrega o setup correspondente.
  2. ALIMENTAR    -> A peça entra pela esteira exclusiva do seu modelo:
                     - Esteira da Esquerda: exclusiva para W22 (Carcaça de motor aletada).
                     - Esteira da Direita:  exclusiva para W12 (Peça/Flange escalonada distinta).
  3. CARREGAR CNC -> Robô coleta a peça na esteira ativa (presa suavemente à garra) e a posiciona no CNC.
  4. USINAR       -> Centro de Usinagem CNC executa o ciclo correspondente ao setup carregado pelo RFID.
  5. INSPEÇÃO     -> Robô retira a mesma peça do CNC e a leva até a Estação de Visão Computacional.
  6. ANALISAR     -> Visão Computacional inspeciona a peça e PAUSA O FLUXO aguardando decisão manual explícita:
                     [✓ APROVAR -> PALETE] ou [✗ REPROVAR -> REFUGO].
  7. SEPARAR      -> Somente após a escolha do usuário, o robô transporta a mesma peça:
                     - Aprovada  -> Palete de Peças Boas.
                     - Reprovada -> Lixeira / Container de Refugo (ao lado do palete).

Nota: Simulação 100% visual e local (não conecta nem envia comandos a equipamentos reais).
"""
import os
import sys
import time
import math
import ctypes
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
X64 = os.path.join(HERE, "x64")
if os.path.exists(X64):
    os.environ["PATH"] = X64 + os.pathsep + os.environ.get("PATH", "")
    for dll in ["dxil.dll", "libglapi.dll", "libgallium_wgl.dll", "opengl32.dll"]:
        p = os.path.join(X64, dll)
        if os.path.exists(p):
            try:
                ctypes.CDLL(p)
            except Exception:
                pass

import numpy as np
import mujoco
import mujoco.viewer

XML_DEFAULT = os.path.abspath(os.path.join(HERE, "..", "models", "arm.xml"))

# Coordenadas exatas dos pivôs no frame neutro (extraídas do CAD / STLs em metros)
P_J1 = np.array([0.022828, 0.051405, 0.054312])
P_J2 = np.array([0.034824, 0.057804, 0.077586])
P_J3 = np.array([0.022953, 0.012061, 0.123375])
P_GRIP0 = np.array([0.023550, 0.126490, 0.106960])
Z_FLOOR = 0.030236

# Coordenadas das Estações da Célula (no raio de alcance cinemático R = 104.5 mm do robô)
# Esteira Esquerda -> Exclusiva W22 (Carcaça)
POS_ESTEIRA_ESQ_W22_START = np.array([0.2150, 0.1213, 0.0442])
POS_ESTEIRA_ESQ_W22_PICK  = np.array([0.1005, 0.1213, 0.0442])

# Esteira Direita -> Exclusiva W12 (Peça Flangeada)
POS_ESTEIRA_DIR_W12_START = np.array([0.2350, 0.0837, 0.0442])
POS_ESTEIRA_DIR_W12_PICK  = np.array([0.1222, 0.0837, 0.0442])

# CNC, Visão Computacional, Lixeira/Refugo e Palete
POS_CNC_MESA     = np.array([0.0228,  0.1559, 0.0442])
POS_INSPECAO_CAM = np.array([-0.0628, 0.1113, 0.0442])
POS_CACAMBA_NOK  = np.array([-0.0741, 0.0123, 0.0520])
POS_PALLET_OK    = np.array([0.1197,  0.0123, 0.0520])

BALL_SPAWN_POS = POS_ESTEIRA_ESQ_W22_PICK.copy()

# Limites operacionais seguros das 4 juntas
J1_MIN_DEG, J1_MAX_DEG = -120.0, 120.0
J2_MIN_DEG, J2_MAX_DEG = -72.0, 60.0
J3_MIN_DEG, J3_MAX_DEG = -35.0, 65.0
GARRA_MIN_DEG = 0.0
GARRA_MAX_DEG = 38.0

JOINT_MIN_DEGS = (J1_MIN_DEG, J2_MIN_DEG, J3_MIN_DEG, GARRA_MIN_DEG)
JOINT_MAX_DEGS = (J1_MAX_DEG, J2_MAX_DEG, J3_MAX_DEG, GARRA_MAX_DEG)

PCA9685_FREQ_HZ = 50.0
MG90_MIN_US = 544.0
MG90_CENTER_US = 1500.0
MG90_MAX_US = 2400.0


def j3_min_safe_for_j2(j2_deg: float) -> float:
    val = 0.0051 * (j2_deg * j2_deg) - 0.520 * j2_deg - 35.2
    return max(J3_MIN_DEG, min(J3_MAX_DEG, val))


def clamp_safe_workspace(j1_deg: float, j2_deg: float, j3_deg: float, j4_deg: float):
    j1 = max(J1_MIN_DEG, min(J1_MAX_DEG, float(j1_deg)))
    j2 = max(J2_MIN_DEG, min(J2_MAX_DEG, float(j2_deg)))
    j3_floor_min = j3_min_safe_for_j2(j2)
    j3 = max(j3_floor_min, min(J3_MAX_DEG, float(j3_deg)))
    j4 = max(GARRA_MIN_DEG, min(GARRA_MAX_DEG, float(j4_deg)))
    return j1, j2, j3, j4


def deg_to_pca9685(deg: float, freq_hz: float = PCA9685_FREQ_HZ):
    clamped = max(-90.0, min(90.0, float(deg)))
    if clamped >= 0.0:
        pulse_us = MG90_CENTER_US + (clamped / 90.0) * (MG90_MAX_US - MG90_CENTER_US)
    else:
        pulse_us = MG90_CENTER_US + (clamped / 90.0) * (MG90_CENTER_US - MG90_MIN_US)
    period_us = 1_000_000.0 / freq_hz
    tick = int(round((pulse_us / period_us) * 4096.0))
    tick = max(0, min(4095, tick))
    return pulse_us, tick


def solve_ik_3d(x: float, y: float, z: float):
    """Cinemática Inversa 3D analítica para posicionar o centro da garra em (x, y, z)."""
    z_safe = max(float(z), Z_FLOOR + 0.0135)
    dx = x - P_J1[0]
    dy = y - P_J1[1]
    r_xy = math.hypot(dx, dy)
    dx0 = P_GRIP0[0] - P_J1[0]
    if r_xy < abs(dx0) + 0.045:
        return None

    y_local = math.sqrt(max(1e-8, r_xy * r_xy - dx0 * dx0))
    j1 = math.atan2(-dx, dy) + math.atan2(dx0, y_local)
    y_eq = P_J1[1] + y_local

    v1_y, v1_z = P_J3[1] - P_J2[1], P_J3[2] - P_J2[2]
    v2_y, v2_z = P_GRIP0[1] - P_J3[1], P_GRIP0[2] - P_J3[2]
    L1 = math.hypot(v1_y, v1_z)
    L2 = math.hypot(v2_y, v2_z)
    phi1 = math.atan2(v1_z, v1_y)
    phi2 = math.atan2(v2_z, v2_y)

    Dy = y_eq - P_J2[1]
    Dz = z_safe - P_J2[2]
    D = math.hypot(Dy, Dz)
    cos_alpha = (D * D - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    if abs(cos_alpha) > 1.0:
        return None

    best = None
    for sgn in (-1.0, 1.0):
        alpha = sgn * math.acos(cos_alpha)
        j3 = alpha - (phi2 - phi1)
        theta_D = math.atan2(Dz, Dy)
        beta = math.atan2(L2 * math.sin(alpha), L1 + L2 * math.cos(alpha))
        j2 = theta_D - phi1 - beta
        j1_d, j2_d, j3_d = math.degrees(j1), math.degrees(j2), math.degrees(j3)
        if J1_MIN_DEG <= j1_d <= J1_MAX_DEG and J2_MIN_DEG <= j2_d <= J2_MAX_DEG and J3_MIN_DEG <= j3_d <= J3_MAX_DEG:
            _, cj2, cj3, _ = clamp_safe_workspace(j1_d, j2_d, j3_d, 0.0)
            score = j2_d
            if best is None or score < best[0]:
                best = (score, j1_d, cj2, cj3)
    return best[1:] if best else None


def set_piece_pose(model: mujoco.MjModel, data: mujoco.MjData, pos, yaw_rad: float = 0.0):
    """Atualiza suavemente a posição e orientação da peça do processo sem saltos."""
    ball_jnt_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, "bolinha_free")
    if ball_jnt_id >= 0:
        qpos_adr = model.jnt_qposadr[ball_jnt_id]
        qvel_adr = model.jnt_dofadr[ball_jnt_id]
        data.qpos[qpos_adr : qpos_adr + 3] = pos
        cy = math.cos(yaw_rad * 0.5)
        sy = math.sin(yaw_rad * 0.5)
        data.qpos[qpos_adr + 3 : qpos_adr + 7] = [cy, 0.0, 0.0, sy]
        data.qvel[qvel_adr : qvel_adr + 6] = 0.0


def reset_ball(model: mujoco.MjModel, data: mujoco.MjData, pos=BALL_SPAWN_POS):
    set_piece_pose(model, data, pos, 0.0)
    mujoco.mj_forward(model, data)


class VirtualControllerBridge:
    """Simulador local de telemetria (não abre conexões nem envia comandos a equipamentos reais)."""

    def __init__(self, port: str = "", baud: int = 115200):
        self.port = "SIM-LOCAL"
        self.baud = baud
        self.auto_wokwi = False
        self.status_msg = "SIMULAÇÃO VISUAL LOCAL (SEM HARDWARE REAL)"

    @property
    def is_connected(self) -> bool:
        return False

    def connect(self, port: str = "", quiet: bool = False) -> bool:
        self.status_msg = "MODO SIMULAÇÃO VISUAL (OFFLINE)"
        return False

    def disconnect(self):
        self.status_msg = "SIMULAÇÃO VISUAL LOCAL"

    def send_command(self, line: str):
        pass

    def stream_joints_deg(self, degs):
        pass


class CelulaCNCFlowController:
    """Controlador Didático das 7 Etapas da Célula CNC com Pausa Obrigatória de Inspeção."""

    FLOW_STAGES = [
        (1, "1. RFID SETUP",   "Leitor RFID único identifica W12/W22", "#0ea5e9"),
        (2, "2. ALIMENTAR",    "Esteira exclusiva avança a peça",      "#0284c7"),
        (3, "3. CARREGAR CNC", "Robô coleta na esteira e carrega CNC", "#2563eb"),
        (4, "4. USINAR",       "CNC executa programa do setup RFID",   "#3b82f6"),
        (5, "5. P/ INSPEÇÃO",  "Robô leva mesma peça à Visão",         "#7c3aed"),
        (6, "6. VISÃO (PAUSA)", "Aguarda escolha: Aprovar / Reprovar", "#d97706"),
        (7, "7. SEPARAR",      "Robô leva ao Palete ou ao Refugo",     "#10b981"),
    ]

    def __init__(self, model: mujoco.MjModel, data: mujoco.MjData):
        self.model = model
        self.data = data
        self.ball_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "bolinha")
        self.w22_geom_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "peca_w22_geom")
        self.w12_geom_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "peca_w12_geom")
        self.esteira_w22_geom_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "esteira_w22_geom")
        self.esteira_w12_geom_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "esteira_w12_geom")
        self.rfid_beam_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "rfid_beam")
        self.cam_beam_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "cam_beam")
        self.cnc_beacon_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "cnc_beacon")
        self.cnc_laser_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "cnc_laser_beam")
        self.spindle_body_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "cnc_spindle_head")
        self.grip_site_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_SITE, "grip_center")

        self.ok_slot_ids = [
            mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"ok_slot_{i}") for i in range(1, 7)
        ]
        self.nok_slot_ids = [
            mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"nok_slot_{i}") for i in range(1, 5)
        ]

        # Contadores separados por modelo (W12 / W22) e por destino (palete / refugo)
        self.stats = {
            "W22": {"palete": 0, "refugo": 0},
            "W12": {"palete": 0, "refugo": 0},
        }
        self.cycle_count = 0
        self.current_stage = 1
        self.sub_phase = 0
        self.phase_time = 0.0
        self.phase_duration = 1.0

        # Seleção de modelo: "AUTO" (alterna W22 e W12), "W22" (Esteira Esquerda) ou "W12" (Esteira Direita)
        self.selected_model_mode = "AUTO"
        self.active_model = "W22"          # "W22" (Carcaça) ou "W12" (Flange)
        self.active_conveyor_name = "Esteira Esquerda (Exclusiva W22)"
        self.active_setup_name = "SETUP-W22 · Desbaste & Furação Carcaça"
        self.active_equipment = "Leitor RFID Único"
        self.indicated_destination = "Aguardando Inspeção Visual"

        # Estado da escolha manual obrigatória após a inspeção visual (Etapa 6)
        self.waiting_verdict = False
        self.verdict_approved = None       # True = Aprovar (Palete), False = Reprovar (Refugo)

        self.status_text = "Pronto para iniciar ciclo didático"
        self.carrying_piece = False
        self.piece_pos = POS_ESTEIRA_ESQ_W22_START.copy()
        self.piece_yaw = 0.0
        self.grasp_offset = np.zeros(3)
        self.release_start_pos = POS_CNC_MESA.copy()
        self.release_target_pos = POS_CNC_MESA.copy()

        self.start_ctrl_deg = np.zeros(4)
        self.target_ctrl_deg = np.zeros(4)

        # Soluções IK 3D para cada estação
        self.ik_w22_hover = solve_ik_3d(POS_ESTEIRA_ESQ_W22_PICK[0], POS_ESTEIRA_ESQ_W22_PICK[1], 0.076)
        self.ik_w22_grasp = solve_ik_3d(POS_ESTEIRA_ESQ_W22_PICK[0], POS_ESTEIRA_ESQ_W22_PICK[1], 0.0442)
        self.ik_w12_hover = solve_ik_3d(POS_ESTEIRA_DIR_W12_PICK[0], POS_ESTEIRA_DIR_W12_PICK[1], 0.076)
        self.ik_w12_grasp = solve_ik_3d(POS_ESTEIRA_DIR_W12_PICK[0], POS_ESTEIRA_DIR_W12_PICK[1], 0.0442)
        self.ik_cnc_hover = solve_ik_3d(POS_CNC_MESA[0], POS_CNC_MESA[1], 0.076)
        self.ik_cnc_grasp = solve_ik_3d(POS_CNC_MESA[0], POS_CNC_MESA[1], 0.0442)
        self.ik_cam_hover = solve_ik_3d(POS_INSPECAO_CAM[0], POS_INSPECAO_CAM[1], 0.076)
        self.ik_cam_grasp = solve_ik_3d(POS_INSPECAO_CAM[0], POS_INSPECAO_CAM[1], 0.0442)
        self.ik_ok_hover  = solve_ik_3d(POS_PALLET_OK[0], POS_PALLET_OK[1], 0.076)
        self.ik_ok_drop   = solve_ik_3d(POS_PALLET_OK[0], POS_PALLET_OK[1], 0.052)
        self.ik_nok_hover = solve_ik_3d(POS_CACAMBA_NOK[0], POS_CACAMBA_NOK[1], 0.076)
        self.ik_nok_drop  = solve_ik_3d(POS_CACAMBA_NOK[0], POS_CACAMBA_NOK[1], 0.052)

    @property
    def ok_count(self) -> int:
        return self.stats["W22"]["palete"] + self.stats["W12"]["palete"]

    @property
    def nok_count(self) -> int:
        return self.stats["W22"]["refugo"] + self.stats["W12"]["refugo"]

    def _set_geom_rgba(self, geom_id: int, rgba):
        if geom_id >= 0:
            self.model.geom_rgba[geom_id] = rgba

    def _set_active_piece_color(self, rgb):
        """Exibe apenas a malha do modelo ativo (Carcaça W22 ou Peça W12) com a cor atual do processo."""
        if self.active_model == "W22":
            self._set_geom_rgba(self.w22_geom_id, [rgb[0], rgb[1], rgb[2], 1.0])
            self._set_geom_rgba(self.w12_geom_id, [0.0, 0.0, 0.0, 0.0])
        else:
            self._set_geom_rgba(self.w22_geom_id, [0.0, 0.0, 0.0, 0.0])
            self._set_geom_rgba(self.w12_geom_id, [rgb[0], rgb[1], rgb[2], 1.0])

    def _highlight_active_conveyor(self):
        if self.active_model == "W22":
            self._set_geom_rgba(self.esteira_w22_geom_id, [0.22, 0.46, 0.68, 1.0])
            self._set_geom_rgba(self.esteira_w12_geom_id, [0.26, 0.30, 0.35, 1.0])
        else:
            self._set_geom_rgba(self.esteira_w22_geom_id, [0.26, 0.30, 0.35, 1.0])
            self._set_geom_rgba(self.esteira_w12_geom_id, [0.58, 0.42, 0.20, 1.0])

    def _current_ctrl_deg(self) -> np.ndarray:
        return np.degrees(self.data.ctrl[:4].copy())

    def cycle_model_selector(self):
        """Alterna o seletor de modelo entre AUTO (W22/W12), Somente W22 (Esquerda) e Somente W12 (Direita)."""
        modes = ["AUTO", "W22", "W12"]
        nxt = modes[(modes.index(self.selected_model_mode) + 1) % len(modes)]
        self.selected_model_mode = nxt
        if nxt in ("W22", "W12") and self.current_stage in (1, 2):
            self.active_model = nxt
            self.jump_to_stage(1, preserve_cycle=True)

    def select_specific_model(self, model_name: str):
        if model_name in ("W22", "W12"):
            self.selected_model_mode = model_name
            self.active_model = model_name
            self.jump_to_stage(1, preserve_cycle=True)

    def submit_verdict(self, approved: bool):
        """Recebe a escolha manual explícita do usuário ('Aprovar' ou 'Reprovar') após a inspeção."""
        if not self.waiting_verdict and self.current_stage != 6:
            return
        self.waiting_verdict = False
        self.verdict_approved = bool(approved)
        if approved:
            self.indicated_destination = f"Palete de Peças Boas ({self.active_model} Aprovada)"
            self._set_geom_rgba(self.cam_beam_id, [0.15, 0.90, 0.45, 0.65])
            self._set_active_piece_color([0.18, 0.85, 0.42])
        else:
            self.indicated_destination = f"Lixeira / Refugo ({self.active_model} Reprovada)"
            self._set_geom_rgba(self.cam_beam_id, [0.95, 0.20, 0.20, 0.65])
            self._set_active_piece_color([0.95, 0.22, 0.22])
        self._enter_subphase(70)

    def start(self):
        self.jump_to_stage(1)

    def jump_to_stage(self, stage: int, preserve_cycle: bool = False):
        """Transiciona para a etapa (1..7), respeitando o bloqueio obrigatório de veredito na etapa 7."""
        stage = max(1, min(7, int(stage)))
        if stage == 7 and self.verdict_approved is None:
            # Não permite pular para o transporte final sem antes escolher Aprovar ou Reprovar
            stage = 6

        self.current_stage = stage
        self.carrying_piece = False
        self.waiting_verdict = False
        self._set_geom_rgba(self.rfid_beam_id, [0.1, 0.7, 1.0, 0.0])
        self._set_geom_rgba(self.cnc_laser_id, [0.2, 0.8, 1.0, 0.0])
        self._set_geom_rgba(self.cnc_beacon_id, [0.2, 0.65, 0.95, 0.35])
        self._set_geom_rgba(self.cam_beam_id, [0.60, 0.35, 0.95, 0.12])
        if self.spindle_body_id >= 0:
            self.model.body_pos[self.spindle_body_id] = [0.0, -0.055, 0.065]

        if stage == 1:
            if not preserve_cycle:
                self.cycle_count += 1
            if self.selected_model_mode == "W22":
                self.active_model = "W22"
            elif self.selected_model_mode == "W12":
                self.active_model = "W12"
            else:
                self.active_model = "W22" if (self.cycle_count % 2 == 1) else "W12"

            if self.active_model == "W22":
                self.active_conveyor_name = "Esteira Esquerda (Exclusiva W22 - Carcaça)"
                self.active_setup_name = "SETUP #W22 · Usinagem Carcaça Aletada"
            else:
                self.active_conveyor_name = "Esteira Direita (Exclusiva W12 - Flange)"
                self.active_setup_name = "SETUP #W12 · Usinagem Flange Escalonada"

            self.verdict_approved = None
            self.indicated_destination = "Aguardando Inspeção Visual"
            self._highlight_active_conveyor()
            self._enter_subphase(10)
        elif stage == 2:
            self._highlight_active_conveyor()
            self._enter_subphase(20)
        elif stage == 3:
            pick_pos = POS_ESTEIRA_ESQ_W22_PICK if self.active_model == "W22" else POS_ESTEIRA_DIR_W12_PICK
            self.piece_pos = pick_pos.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            base_col = [0.10, 0.48, 0.86] if self.active_model == "W22" else [0.90, 0.55, 0.18]
            self._set_active_piece_color(base_col)
            self._enter_subphase(30)
        elif stage == 4:
            self.piece_pos = POS_CNC_MESA.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            base_col = [0.10, 0.48, 0.86] if self.active_model == "W22" else [0.90, 0.55, 0.18]
            self._set_active_piece_color(base_col)
            self._enter_subphase(40)
        elif stage == 5:
            self.piece_pos = POS_CNC_MESA.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self._set_active_piece_color([0.70, 0.82, 0.96])
            self._enter_subphase(50)
        elif stage == 6:
            self.piece_pos = POS_INSPECAO_CAM.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self._set_active_piece_color([0.70, 0.82, 0.96])
            self.verdict_approved = None
            self._enter_subphase(60)
        elif stage == 7:
            self.piece_pos = POS_INSPECAO_CAM.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self._enter_subphase(70)

    def advance_next_stage(self):
        """Avança para a próxima etapa, mas respeita a pausa obrigatória da Etapa 6."""
        if self.current_stage == 6 and self.verdict_approved is None:
            self.status_text = "⚠ ESCOLHA OBRIGATÓRIA: Clique em [✓ APROVAR] ou [✗ REPROVAR] para prosseguir!"
            return
        nxt = (self.current_stage % 7) + 1
        self.jump_to_stage(nxt)

    def _begin_grasp(self):
        """Inicia o transporte contínuo capturando o offset exato entre a peça e a garra (sem saltos)."""
        self.carrying_piece = True
        if self.grip_site_id >= 0:
            gpos = self.data.site_xpos[self.grip_site_id].copy()
            self.grasp_offset = self.piece_pos - gpos
        else:
            self.grasp_offset = np.zeros(3)

    def _begin_release(self, target_pos: np.ndarray):
        """Inicia a deposição suave da peça no ponto exato da estação."""
        self.carrying_piece = False
        self.release_start_pos = self.piece_pos.copy()
        self.release_target_pos = target_pos.copy()

    def _record_stored_piece_visual(self, approved: bool):
        """Atualiza os slots visuais permanentes no Palete (OK) ou na Lixeira/Refugo (NOK)."""
        if approved:
            total_ok = self.ok_count
            slot_idx = (total_ok - 1) % len(self.ok_slot_ids)
            gid = self.ok_slot_ids[slot_idx]
            col = [0.15, 0.82, 0.45, 1.0] if self.active_model == "W22" else [0.28, 0.88, 0.35, 1.0]
            self._set_geom_rgba(gid, col)
        else:
            total_nok = self.nok_count
            slot_idx = (total_nok - 1) % len(self.nok_slot_ids)
            gid = self.nok_slot_ids[slot_idx]
            col = [0.92, 0.22, 0.22, 1.0] if self.active_model == "W22" else [0.95, 0.35, 0.18, 1.0]
            self._set_geom_rgba(gid, col)

    def _enter_subphase(self, sp: int):
        self.sub_phase = sp
        self.phase_time = 0.0
        self.start_ctrl_deg = self._current_ctrl_deg()

        is_w22 = (self.active_model == "W22")
        ik_pick_h = self.ik_w22_hover if is_w22 else self.ik_w12_hover
        ik_pick_g = self.ik_w22_grasp if is_w22 else self.ik_w12_grasp
        start_pos = POS_ESTEIRA_ESQ_W22_START if is_w22 else POS_ESTEIRA_DIR_W12_START
        pick_pos  = POS_ESTEIRA_ESQ_W22_PICK  if is_w22 else POS_ESTEIRA_DIR_W12_PICK
        peca_desc = "Carcaça W22" if is_w22 else "Peça W12"
        est_curta = "Esteira Esquerda (W22)" if is_w22 else "Esteira Direita (W12)"

        # ==================== ETAPA 1: IDENTIFICAR (LEITOR RFID ÚNICO) ====================
        if sp == 10:
            self.current_stage = 1
            self.carrying_piece = False
            self.active_equipment = "Leitor RFID Único"
            self.indicated_destination = "Centro de Usinagem CNC"
            self.piece_pos = start_pos.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            base_col = [0.10, 0.48, 0.86] if is_w22 else [0.90, 0.55, 0.18]
            self._set_active_piece_color(base_col)
            self._set_geom_rgba(self.rfid_beam_id, [0.10, 0.80, 1.00, 0.70])
            self.target_ctrl_deg = np.array([ik_pick_h[0], -25.0, 15.0, 34.0])
            self.phase_duration = 1.00
            self.status_text = f"[1/7 RFID] Leitor RFID detectou {peca_desc} -> Carregando {self.active_setup_name}"

        # ==================== ETAPA 2: ALIMENTAR (ESTEIRA EXCLUSIVA W22 OU W12) ====================
        elif sp == 20:
            self.current_stage = 2
            self.carrying_piece = False
            self.active_equipment = est_curta
            self._set_geom_rgba(self.rfid_beam_id, [0.10, 0.80, 1.00, 0.20])
            self.target_ctrl_deg = np.array([ik_pick_h[0], ik_pick_h[1], ik_pick_h[2], 34.0])
            self.phase_duration = 1.15
            self.status_text = f"[2/7 ALIMENTAR] {est_curta} transportando {peca_desc} até o ponto de coleta..."

        # ==================== ETAPA 3: CARREGAR CNC (ROBÔ COLETA -> CNC) ====================
        elif sp == 30:
            self.current_stage = 3
            self.active_equipment = "Robô Manipulador 4-DOF"
            self._set_geom_rgba(self.rfid_beam_id, [0.10, 0.80, 1.00, 0.0])
            self.piece_pos = pick_pos.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self.target_ctrl_deg = np.array([ik_pick_g[0], ik_pick_g[1], ik_pick_g[2], 34.0])
            self.phase_duration = 0.70
            self.status_text = f"[3/7 CARREGAR CNC] Robô aproximando da {est_curta}..."
        elif sp == 31:
            self.target_ctrl_deg = np.array([ik_pick_g[0], ik_pick_g[1], ik_pick_g[2], 1.5])
            self.phase_duration = 0.50
            self.status_text = f"[3/7 CARREGAR CNC] Fechando garra na {peca_desc}..."
        elif sp == 32:
            self._begin_grasp()
            self.target_ctrl_deg = np.array([ik_pick_h[0], -22.0, 12.0, 1.5])
            self.phase_duration = 0.65
            self.status_text = f"[3/7 CARREGAR CNC] Erguendo {peca_desc} da {est_curta}..."
        elif sp == 33:
            self.target_ctrl_deg = np.array([self.ik_cnc_hover[0], -22.0, 12.0, 1.5])
            self.phase_duration = 0.85
            self.status_text = f"[3/7 CARREGAR CNC] Deslocando {peca_desc} para o Centro de Usinagem CNC..."
        elif sp == 34:
            self.target_ctrl_deg = np.array([self.ik_cnc_grasp[0], self.ik_cnc_grasp[1], self.ik_cnc_grasp[2], 1.5])
            self.phase_duration = 0.70
            self.status_text = f"[3/7 CARREGAR CNC] Depositando {peca_desc} na mesa do CNC..."
        elif sp == 35:
            self._begin_release(POS_CNC_MESA)
            self.target_ctrl_deg = np.array([self.ik_cnc_hover[0], -20.0, 10.0, 34.0])
            self.phase_duration = 0.65
            self.status_text = f"[3/7 CARREGAR CNC] {peca_desc} posicionada no CNC; robô recuando..."

        # ==================== ETAPA 4: USINAR (MÁQUINA CNC) ====================
        elif sp == 40:
            self.current_stage = 4
            self.carrying_piece = False
            self.active_equipment = "Centro de Usinagem CNC"
            self.indicated_destination = "Estação de Visão Computacional"
            self.piece_pos = POS_CNC_MESA.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self._set_geom_rgba(self.cnc_beacon_id, [0.10, 0.90, 1.00, 0.95])
            self._set_geom_rgba(self.cnc_laser_id, [0.20, 0.85, 1.00, 0.55])
            self.target_ctrl_deg = np.array([0.0, -15.0, 8.0, 18.0])
            self.phase_duration = 1.55
            self.status_text = f"[4/7 USINAR] CNC executando {self.active_setup_name}..."

        # ==================== ETAPA 5: LEVAR À INSPEÇÃO (CNC -> VISÃO) ====================
        elif sp == 50:
            self.current_stage = 5
            self.active_equipment = "Robô Manipulador 4-DOF"
            self._set_geom_rgba(self.cnc_beacon_id, [0.20, 0.65, 0.95, 0.35])
            self._set_geom_rgba(self.cnc_laser_id, [0.20, 0.85, 1.00, 0.0])
            if self.spindle_body_id >= 0:
                self.model.body_pos[self.spindle_body_id] = [0.0, -0.055, 0.065]
            self._set_active_piece_color([0.70, 0.82, 0.96])
            self.target_ctrl_deg = np.array([self.ik_cnc_grasp[0], self.ik_cnc_grasp[1], self.ik_cnc_grasp[2], 34.0])
            self.phase_duration = 0.70
            self.status_text = f"[5/7 INSPEÇÃO] Robô entrando no CNC para retirar {peca_desc} usinada..."
        elif sp == 51:
            self.target_ctrl_deg = np.array([self.ik_cnc_grasp[0], self.ik_cnc_grasp[1], self.ik_cnc_grasp[2], 1.5])
            self.phase_duration = 0.50
            self.status_text = f"[5/7 INSPEÇÃO] Fechando garra na {peca_desc} usinada..."
        elif sp == 52:
            self._begin_grasp()
            self.target_ctrl_deg = np.array([self.ik_cnc_hover[0], -22.0, 12.0, 1.5])
            self.phase_duration = 0.60
            self.status_text = f"[5/7 INSPEÇÃO] Retirando {peca_desc} do CNC..."
        elif sp == 53:
            self.target_ctrl_deg = np.array([self.ik_cam_hover[0], -22.0, 12.0, 1.5])
            self.phase_duration = 0.85
            self.status_text = f"[5/7 INSPEÇÃO] Transportando {peca_desc} para a Estação de Visão..."
        elif sp == 54:
            self.target_ctrl_deg = np.array([self.ik_cam_grasp[0], self.ik_cam_grasp[1], self.ik_cam_grasp[2], 1.5])
            self.phase_duration = 0.70
            self.status_text = f"[5/7 INSPEÇÃO] Depositando {peca_desc} sob a câmera de inspeção..."
        elif sp == 55:
            self._begin_release(POS_INSPECAO_CAM)
            self.target_ctrl_deg = np.array([self.ik_cam_hover[0], -18.0, 8.0, 34.0])
            self.phase_duration = 0.65
            self.status_text = f"[5/7 INSPEÇÃO] {peca_desc} posicionada na Visão Computacional"

        # ==================== ETAPA 6: ANALISAR E PAUSAR PARA VEREDITO MANUAL ====================
        elif sp == 60:
            self.current_stage = 6
            self.carrying_piece = False
            self.active_equipment = "Visão Computacional (ESP32-CAM)"
            self.indicated_destination = "AGUARDANDO ESCOLHA (Palete ou Refugo)"
            self.piece_pos = POS_INSPECAO_CAM.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            self._set_geom_rgba(self.cam_beam_id, [0.65, 0.35, 1.00, 0.62])
            self.target_ctrl_deg = np.array([self.ik_cam_hover[0], -18.0, 8.0, 34.0])
            self.phase_duration = 1.00
            self.status_text = f"[6/7 VISÃO] Escaneando {peca_desc} na câmera de inspeção..."
        elif sp == 61:
            # PAUSA OBRIGATÓRIA: O fluxo aguarda a escolha manual "Aprovar" ou "Reprovar"
            self.current_stage = 6
            self.waiting_verdict = True
            self.active_equipment = "Visão Computacional (Aguardando Operador)"
            self.indicated_destination = "Escolha [APROVAR -> Palete] ou [REPROVAR -> Refugo]"
            self.target_ctrl_deg = np.array([self.ik_cam_hover[0], -18.0, 8.0, 34.0])
            self.phase_duration = 0.50
            self.status_text = f"⏸ INSPEÇÃO CONCLUÍDA ({peca_desc}): Escolha [✓ APROVAR] ou [✗ REPROVAR] no painel (ou teclas A / X)"

        # ==================== ETAPA 7: SEPARAR (TRANSPORTE PÓS-DECISÃO MANUAL) ====================
        elif sp == 70:
            self.current_stage = 7
            self.waiting_verdict = False
            self.active_equipment = "Robô Manipulador 4-DOF"
            self.target_ctrl_deg = np.array([self.ik_cam_grasp[0], self.ik_cam_grasp[1], self.ik_cam_grasp[2], 34.0])
            self.phase_duration = 0.65
            veredito_txt = "APROVADA" if self.verdict_approved else "REPROVADA"
            self.status_text = f"[7/7 SEPARAR] Descendo para coletar {peca_desc} ({veredito_txt})..."
        elif sp == 71:
            self.target_ctrl_deg = np.array([self.ik_cam_grasp[0], self.ik_cam_grasp[1], self.ik_cam_grasp[2], 1.5])
            self.phase_duration = 0.45
            self.status_text = f"[7/7 SEPARAR] Garra fechada na {peca_desc}..."
        elif sp == 72:
            self._begin_grasp()
            self._set_geom_rgba(self.cam_beam_id, [0.60, 0.35, 0.95, 0.12])
            self.target_ctrl_deg = np.array([self.ik_cam_hover[0], -22.0, 12.0, 1.5])
            self.phase_duration = 0.60
            self.status_text = f"[7/7 SEPARAR] Erguendo {peca_desc} da estação de inspeção..."
        elif sp == 73:
            dest_ik = self.ik_ok_hover if self.verdict_approved else self.ik_nok_hover
            dest_nome = "PALETE (Peças Boas)" if self.verdict_approved else "LIXEIRA / REFUGO (Ao lado do Palete)"
            self.target_ctrl_deg = np.array([dest_ik[0], -24.0, 14.0, 1.5])
            self.phase_duration = 1.10
            self.status_text = f"[7/7 SEPARAR] Transportando {peca_desc} para {dest_nome}..."
        elif sp == 74:
            dest_drop = self.ik_ok_drop if self.verdict_approved else self.ik_nok_drop
            self.target_ctrl_deg = np.array([dest_drop[0], dest_drop[1], dest_drop[2], 1.5])
            self.phase_duration = 0.65
            self.status_text = f"[7/7 SEPARAR] Posicionando {peca_desc} no destino..."
        elif sp == 75:
            dest_pos = POS_PALLET_OK if self.verdict_approved else POS_CACAMBA_NOK
            self._begin_release(dest_pos)
            if self.verdict_approved:
                self.stats[self.active_model]["palete"] += 1
                self.active_equipment = "Palete de Peças Boas"
            else:
                self.stats[self.active_model]["refugo"] += 1
                self.active_equipment = "Lixeira / Container de Refugo"
            self._record_stored_piece_visual(bool(self.verdict_approved))
            dest_drop = self.ik_ok_drop if self.verdict_approved else self.ik_nok_drop
            self.target_ctrl_deg = np.array([dest_drop[0], -26.0, 14.0, 34.0])
            self.phase_duration = 0.85
            res_msg = "Palete (Aprovada)" if self.verdict_approved else "Lixeira/Refugo (Reprovada)"
            self.status_text = f"[7/7 CONCLUÍDO] {peca_desc} entregue em {res_msg}! Iniciando próximo ciclo..."

    def step(self, dt: float) -> np.ndarray:
        if self.sub_phase == 0:
            self.start()

        # Se estiver na sub-fase 61 (pausa obrigatória aguardando escolha manual Aprovar/Reprovar):
        if self.sub_phase == 61 and self.waiting_verdict:
            set_piece_pose(self.model, self.data, POS_INSPECAO_CAM, 0.0)
            pulse = 0.45 + 0.25 * math.sin(time.time() * 6.0)
            self._set_geom_rgba(self.cam_beam_id, [0.95, 0.65, 0.15, pulse])
            return self.target_ctrl_deg.copy()

        self.phase_time += dt
        u = min(1.0, self.phase_time / max(1e-4, self.phase_duration))
        alpha = 0.5 * (1.0 - math.cos(math.pi * u))
        cmd_deg = self.start_ctrl_deg + alpha * (self.target_ctrl_deg - self.start_ctrl_deg)

        is_w22 = (self.active_model == "W22")

        # Etapa 2: Esteira exclusiva deslizando a peça suavemente até o ponto de coleta
        if self.sub_phase == 20:
            p0 = POS_ESTEIRA_ESQ_W22_START if is_w22 else POS_ESTEIRA_DIR_W12_START
            p1 = POS_ESTEIRA_ESQ_W22_PICK  if is_w22 else POS_ESTEIRA_DIR_W12_PICK
            self.piece_pos = p0 + alpha * (p1 - p0)
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)

        # Etapa 4: Cabeçote do CNC descendo e usinando a peça
        elif self.sub_phase == 40:
            self.piece_pos = POS_CNC_MESA.copy()
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)
            if self.spindle_body_id >= 0:
                dz = -0.018 * math.sin(math.pi * u)
                dx_vib = 0.002 * math.sin(28.0 * u)
                self.model.body_pos[self.spindle_body_id] = [dx_vib, -0.055, 0.065 + dz]
            base_c = np.array([0.10, 0.48, 0.86]) if is_w22 else np.array([0.90, 0.55, 0.18])
            mach_c = np.array([0.70, 0.82, 0.96])
            cur_c = base_c + u * (mach_c - base_c)
            self._set_active_piece_color(cur_c)

        # Transporte suave preso à garra (sem saltos nem troca de objeto)
        if self.carrying_piece and self.grip_site_id >= 0:
            gpos = self.data.site_xpos[self.grip_site_id].copy()
            if self.sub_phase in (32, 52, 72):
                blend = 1.0 - alpha
                self.piece_pos = gpos + blend * self.grasp_offset
            else:
                self.piece_pos = gpos.copy()
            self.piece_yaw = math.radians(cmd_deg[0])
            set_piece_pose(self.model, self.data, self.piece_pos, self.piece_yaw)
        elif self.sub_phase in (35, 55, 75):
            # Deposição suave na estação sem salto
            self.piece_pos = self.release_start_pos + alpha * (self.release_target_pos - self.release_start_pos)
            set_piece_pose(self.model, self.data, self.piece_pos, 0.0)

        if u >= 1.0:
            transitions = {
                10: 20,
                20: 30,
                30: 31, 31: 32, 32: 33, 33: 34, 34: 35, 35: 40,
                40: 50,
                50: 51, 51: 52, 52: 53, 53: 54, 54: 55, 55: 60,
                60: 61,
                70: 71, 71: 72, 72: 73, 73: 74, 74: 75,
            }
            if self.sub_phase in transitions:
                self._enter_subphase(transitions[self.sub_phase])
            elif self.sub_phase == 75:
                self.jump_to_stage(1)

        return cmd_deg


class SimuladorState:
    """Estado compartilhado da simulação visual da Célula CNC."""

    def __init__(self, model: mujoco.MjModel, data: mujoco.MjData, start_desafio: bool = False, serial_port: str = ""):
        self.model = model
        self.data = data
        self.ball_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "bolinha")
        self.auto_loop = start_desafio
        self.max_deg_per_sec = 48.0
        self.pwm_freq_hz = PCA9685_FREQ_HZ
        self.manual_target_deg = np.array([0.0, 0.0, 0.0, 0.0], dtype=float)
        self.smoothed_deg = self.manual_target_deg.copy()
        self.last_written_ctrl = np.radians(self.smoothed_deg)
        self.data.ctrl[:4] = self.last_written_ctrl.copy()
        self.loop_ctrl = CelulaCNCFlowController(model, data)
        self.esp32 = VirtualControllerBridge(port=serial_port)
        self.loop_ctrl.start()
        self.running = True
        self.gui_dirty = True

    def set_mode(self, auto_loop: bool):
        if self.auto_loop == auto_loop:
            return
        self.auto_loop = auto_loop
        if not auto_loop:
            cur_deg = np.degrees(self.data.ctrl[:4].copy())
            self.manual_target_deg[:] = cur_deg
            self.smoothed_deg[:] = cur_deg
        self.gui_dirty = True

    def next_flow_stage(self):
        if not self.auto_loop:
            self.auto_loop = True
        self.loop_ctrl.advance_next_stage()
        self.gui_dirty = True

    def approve_inspected_piece(self):
        if not self.auto_loop:
            self.auto_loop = True
        self.loop_ctrl.submit_verdict(True)
        self.gui_dirty = True

    def reject_inspected_piece(self):
        if not self.auto_loop:
            self.auto_loop = True
        self.loop_ctrl.submit_verdict(False)
        self.gui_dirty = True

    def move_to_ball_ik(self):
        self.set_mode(False)
        bx, by, _ = self.data.xpos[self.ball_id]
        sol = solve_ik_3d(bx, by, 0.0442)
        if sol is not None:
            self.manual_target_deg[:] = [sol[0], sol[1], sol[2], 30.0]
            self.gui_dirty = True

    def reset_zero_mockup(self):
        self.set_mode(False)
        self.manual_target_deg[:] = [0.0, 0.0, 0.0, 0.0]
        self.gui_dirty = True

    def step_controller(self, dt: float):
        if self.auto_loop:
            cmd_deg = np.array(clamp_safe_workspace(*self.loop_ctrl.step(dt)), dtype=float)
            self.manual_target_deg[:] = cmd_deg
            self.smoothed_deg[:] = cmd_deg
            self.last_written_ctrl = np.radians(cmd_deg)
            self.data.ctrl[:4] = self.last_written_ctrl
            self.gui_dirty = True
        else:
            diff_viewer = np.abs(self.data.ctrl[:4] - self.last_written_ctrl)
            if np.any(diff_viewer > 1e-4):
                viewer_deg = np.degrees(self.data.ctrl[:4])
                for i in range(4):
                    if diff_viewer[i] > 1e-4:
                        self.manual_target_deg[i] = viewer_deg[i]
                self.gui_dirty = True

            clamped_target = np.array(clamp_safe_workspace(*self.manual_target_deg), dtype=float)
            self.manual_target_deg[:] = clamped_target

            max_step = self.max_deg_per_sec * dt
            for i in range(4):
                err = self.manual_target_deg[i] - self.smoothed_deg[i]
                if abs(err) <= max_step:
                    self.smoothed_deg[i] = self.manual_target_deg[i]
                else:
                    self.smoothed_deg[i] += math.copysign(max_step, err)

            self.smoothed_deg[:] = clamp_safe_workspace(*self.smoothed_deg)
            self.last_written_ctrl = np.radians(self.smoothed_deg)
            self.data.ctrl[:4] = self.last_written_ctrl


def create_tk_panel(state: SimuladorState):
    """Cria o Painel Didático da Célula CNC com Seleção W12/W22, Aprovação Manual e Contadores Detalhados."""
    import tkinter as tk
    from collections import deque

    W, H = 780, 660
    root = tk.Tk()
    root.title("CÉLULA CNC DIDÁTICA // CONTROLE DE PROCESSO W12 & W22")
    root.geometry(f"{W}x{H}")
    root.configure(bg="#0b0d10")
    root.resizable(False, False)

    cv = tk.Canvas(root, width=W, height=H, bg="#0b0d10", highlightthickness=0, bd=0)
    cv.pack(fill="both", expand=True)

    hist_len = 120
    pulse_history = [deque([1500.0] * hist_len, maxlen=hist_len) for _ in range(4)]

    # ==================== CHASSIS SUPERIOR ====================
    cv.create_polygon(
        18, 18, 250, 18, 270, 6, 510, 6, 530, 18, W - 18, 18,
        W - 6, 30, W - 6, 336, W - 18, 348, 18, 348, 6, 336, 6, 30,
        fill="#1e222a", outline="#4b5563", width=2
    )
    cv.create_polygon(
        24, 26, 252, 26, 272, 12, 508, 12, 528, 26, W - 24, 26,
        W - 14, 36, W - 14, 330, W - 24, 340, 24, 340, 14, 330, 14, 36,
        fill="#13161c", outline="#2d333f", width=1
    )

    cv.create_polygon(
        248, 6, 532, 6, 512, 50, 268, 50,
        fill="#222630", outline="#64748b", width=2
    )
    cv.create_line(276, 47, 504, 47, fill="#38bdf8", width=2)
    cv.create_text(W // 2, 20, text="C É L U L A   C N C", font=("Segoe UI", 12, "bold italic"), fill="#f8fafc")
    cv.create_text(W // 2, 37, text="D E M O N S T R A Ç Ã O   D I D Á T I C A", font=("Consolas", 8, "bold"), fill="#94a3b8")

    cv.create_rectangle(274, 56, 506, 332, fill="#0f1217", outline="#262b36", width=1)

    # ==================== MEDIDORES RADIAIS DUPLOS ====================
    def draw_static_dial(cx, cy, r, top_tag, bot_tag):
        cv.create_oval(cx - r - 8, cy - r - 8, cx + r + 8, cy + r + 8, fill="#262b35", outline="#525b6c", width=2)
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#0c0e12", outline="#333a48", width=2)
        cv.create_oval(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18, outline="#1e2430", width=1)

        for deg in range(-90, 91, 6):
            ang_rad = math.radians(90.0 - deg * (120.0 / 90.0))
            ca, sa = math.cos(ang_rad), math.sin(ang_rad)
            is_major = (deg % 30 == 0)
            r_out = r - 3
            r_in = r - (12 if is_major else 7)
            col = "#cbd5e1" if is_major else "#475569"
            cv.create_line(
                cx + r_in * ca, cy - r_in * sa,
                cx + r_out * ca, cy - r_out * sa,
                fill=col, width=2 if is_major else 1
            )
            if is_major:
                r_txt = r - 22
                cv.create_text(
                    cx + r_txt * ca, cy - r_txt * sa,
                    text=f"{deg:+d}" if deg != 0 else "0",
                    font=("Consolas", 7, "bold"), fill="#94a3b8"
                )

        cv.create_line(cx - r + 24, cy, cx + r - 24, cy, fill="#262c38", width=1)
        cv.create_line(cx - r + 32, cy - 32, cx + r - 32, cy - 32, fill="#1c212b", width=1)
        cv.create_line(cx - r + 32, cy + 32, cx + r - 32, cy + 32, fill="#1c212b", width=1)

        cv.create_rectangle(cx - 42, cy - 66, cx + 42, cy - 48, fill="#171b22", outline="#2e3646")
        cv.create_text(cx, cy - 57, text=top_tag, font=("Segoe UI", 7, "bold"), fill="#94a3b8")

        cv.create_rectangle(cx - 42, cy + 48, cx + 42, cy + 66, fill="#171b22", outline="#2e3646")
        cv.create_text(cx, cy + 57, text=bot_tag, font=("Segoe UI", 7, "bold"), fill="#94a3b8")

    LCX, LCY, DR = 144, 190, 110
    RCX, RCY = 636, 190
    draw_static_dial(LCX, LCY, DR, "J1 BASE", "J2 SHOULDER")
    draw_static_dial(RCX, RCY, DR, "J3 ELBOW", "J4 GRIPPER")

    l_top_deg = cv.create_text(LCX - 8, LCY - 15, text="+0.0°", font=("Consolas", 15, "bold"), fill="#f8fafc")
    l_top_us = cv.create_text(LCX + 46, LCY - 12, text="1500us", font=("Consolas", 8), fill="#ef4444")
    l_bot_deg = cv.create_text(LCX - 8, LCY + 16, text="+0.0°", font=("Consolas", 15, "bold"), fill="#f8fafc")
    l_bot_us = cv.create_text(LCX + 46, LCY + 19, text="1500us", font=("Consolas", 8), fill="#38bdf8")

    r_top_deg = cv.create_text(RCX - 8, RCY - 15, text="+0.0°", font=("Consolas", 15, "bold"), fill="#f8fafc")
    r_top_us = cv.create_text(RCX + 46, RCY - 12, text="1500us", font=("Consolas", 8), fill="#a855f7")
    r_bot_deg = cv.create_text(RCX - 8, RCY + 16, text="+0.0°", font=("Consolas", 15, "bold"), fill="#f8fafc")
    r_bot_us = cv.create_text(RCX + 46, RCY + 19, text="1500us", font=("Consolas", 8), fill="#10b981")

    ptr_j1 = cv.create_polygon(0, 0, 0, 0, 0, 0, fill="#ef4444", outline="#fca5a5")
    ptr_j2 = cv.create_polygon(0, 0, 0, 0, 0, 0, fill="#38bdf8", outline="#bae6fd")
    ptr_j3 = cv.create_polygon(0, 0, 0, 0, 0, 0, fill="#a855f7", outline="#e9d5ff")
    ptr_j4 = cv.create_polygon(0, 0, 0, 0, 0, 0, fill="#10b981", outline="#a7f3d0")

    def update_dial_pointer(poly_id, cx, cy, r, deg_val):
        ang = math.radians(90.0 - max(-90.0, min(90.0, deg_val)) * (120.0 / 90.0))
        ca, sa = math.cos(ang), math.sin(ang)
        pa, psa = -sa, ca
        tip_x, tip_y = cx + (r - 13) * ca, cy - (r - 13) * sa
        b1_x, b1_y = cx + (r - 2) * ca + 4.5 * pa, cy - (r - 2) * sa - 4.5 * psa
        b2_x, b2_y = cx + (r - 2) * ca - 4.5 * pa, cy - (r - 2) * sa + 4.5 * psa
        cv.coords(poly_id, tip_x, tip_y, b1_x, b1_y, b2_x, b2_y)

    # ==================== COLUNA CENTRAL: 5 SLIDERS + CONTROLES DE CICLO ====================
    slider_defs = [
        ("J1 BASE (Z)", J1_MIN_DEG, J1_MAX_DEG, "#ef4444"),
        ("J2 SHOULDER (X)", J2_MIN_DEG, J2_MAX_DEG, "#38bdf8"),
        ("J3 ELBOW (X)", J3_MIN_DEG, J3_MAX_DEG, "#a855f7"),
        ("J4 GRIPPER", GARRA_MIN_DEG, GARRA_MAX_DEG, "#10b981"),
        ("SPEED (DEG/S)", 10.0, 120.0, "#f59e0b"),
    ]

    SX0, SX1 = 290, 490
    SW = SX1 - SX0
    slider_items = []

    for idx, (label, lo, hi, accent) in enumerate(slider_defs):
        sy = 78 + idx * 43
        cv.create_text(SX0, sy - 11, text=label, anchor="w", font=("Segoe UI", 8, "bold"), fill="#cbd5e1")
        val_id = cv.create_text(SX1, sy - 11, text="+0.0°", anchor="e", font=("Consolas", 8, "bold"), fill=accent)

        cv.create_rectangle(SX0, sy, SX1, sy + 10, fill="#090b0e", outline="#272c37")
        for tx in range(SX0 + 4, SX1 - 2, 6):
            cv.create_line(tx, sy + 2, tx, sy + 8, fill="#1e232d", width=1)

        fill_id = cv.create_rectangle(SX0 + 1, sy + 2, SX0 + 1, sy + 8, fill=accent, outline="")
        knob_id = cv.create_oval(SX0 - 6, sy - 3, SX0 + 6, sy + 13, fill="#cbd5e1", outline="#0f172a", width=2)
        slider_items.append((lo, hi, sy, val_id, fill_id, knob_id, accent))

    active_slider = {"idx": None}

    def set_slider_from_x(idx, x_pixel):
        lo, hi, sy, _, _, _, _ = slider_items[idx]
        ratio = max(0.0, min(1.0, (x_pixel - SX0) / float(SW)))
        val = lo + ratio * (hi - lo)
        if idx < 4:
            if state.auto_loop:
                state.set_mode(False)
            state.manual_target_deg[idx] = val
            state.manual_target_deg[:] = clamp_safe_workspace(*state.manual_target_deg)
            state.gui_dirty = True
        else:
            state.max_deg_per_sec = round(val)

    btn_defs = [
        ("REINICIAR", 282, 294, 348, 322, lambda: state.loop_ctrl.jump_to_stage(1)),
        ("INICIAR",   354, 294, 428, 322, lambda: state.set_mode(not state.auto_loop)),
        ("AVANÇAR >", 434, 294, 498, 322, state.next_flow_stage),
    ]
    canvas_btns = []
    for btxt, bx0, by0, bx1, by1, bcmd in btn_defs:
        rid = cv.create_rectangle(bx0, by0, bx1, by1, fill="#1f242f", outline="#475569", width=1)
        tid = cv.create_text((bx0 + bx1) // 2, (by0 + by1) // 2, text=btxt, font=("Segoe UI", 8, "bold"), fill="#e2e8f0")
        canvas_btns.append((rid, tid, bx0, by0, bx1, by1, bcmd))

    # ==================== PAINEL DO FLUXOGRAMA DE 7 ETAPAS + DECISÃO MANUAL ====================
    cv.create_rectangle(14, 354, W - 14, 520, fill="#11151c", outline="#2e3646", width=1)

    active_info_id = cv.create_text(
        24, 368, text="ESTEIRA ATIVA: Esteira Esquerda (W22)  |  EQUIPAMENTO: Leitor RFID Único",
        anchor="w", font=("Segoe UI", 8, "bold"), fill="#38bdf8"
    )
    dest_info_id = cv.create_text(
        W - 24, 368, text="DESTINO: Aguardando Inspeção",
        anchor="e", font=("Consolas", 8, "bold"), fill="#facc15"
    )

    stage_boxes = []
    bw = 102
    gap = 5
    x_start = 20
    for idx, (st_num, st_title, st_desc, st_col) in enumerate(CelulaCNCFlowController.FLOW_STAGES):
        bx0 = x_start + idx * (bw + gap)
        bx1 = bx0 + bw
        by0, by1 = 384, 426
        rect_id = cv.create_rectangle(bx0, by0, bx1, by1, fill="#181d26", outline="#334155", width=1.5)
        title_id = cv.create_text((bx0 + bx1) // 2, by0 + 13, text=st_title, font=("Segoe UI", 7, "bold"), fill="#94a3b8")
        sub_id = cv.create_text((bx0 + bx1) // 2, by0 + 29, text=f"Etapa {st_num}/7", font=("Consolas", 7), fill="#64748b")
        stage_boxes.append((st_num, rect_id, title_id, sub_id, st_col, bx0, by0, bx1, by1))

        def make_jump(s=st_num):
            def _cmd():
                state.auto_loop = True
                state.loop_ctrl.jump_to_stage(s)
                state.gui_dirty = True
            return _cmd

        canvas_btns.append((rect_id, title_id, bx0, by0, bx1, by1, make_jump()))

    live_step_desc_id = cv.create_text(
        24, 442, text="Pronto.",
        anchor="w", font=("Consolas", 8, "bold"), fill="#e2e8f0"
    )

    # Barra de Ações Didáticas: Seleção de Modelo (W22 Esq / W12 Dir) + Veredito Manual Obrigatório (Aprovar / Reprovar)
    w22_btn_rect = cv.create_rectangle(22, 458, 152, 484, fill="#172554", outline="#3b82f6", width=1.5)
    w22_btn_txt  = cv.create_text(87, 471, text="PEÇA W22 (Est. Esq.)", font=("Segoe UI", 7, "bold"), fill="#93c5fd")
    canvas_btns.append((w22_btn_rect, w22_btn_txt, 22, 458, 152, 484, lambda: state.loop_ctrl.select_specific_model("W22")))

    w12_btn_rect = cv.create_rectangle(158, 458, 288, 484, fill="#3b2110", outline="#f59e0b", width=1.5)
    w12_btn_txt  = cv.create_text(223, 471, text="PEÇA W12 (Est. Dir.)", font=("Segoe UI", 7, "bold"), fill="#fcd34d")
    canvas_btns.append((w12_btn_rect, w12_btn_txt, 158, 458, 288, 484, lambda: state.loop_ctrl.select_specific_model("W12")))

    auto_mod_rect = cv.create_rectangle(294, 458, 392, 484, fill="#1e293b", outline="#475569", width=1.5)
    auto_mod_txt  = cv.create_text(343, 471, text="MODO: AUTO", font=("Segoe UI", 7, "bold"), fill="#e2e8f0")
    canvas_btns.append((auto_mod_rect, auto_mod_txt, 294, 458, 392, 484, state.loop_ctrl.cycle_model_selector))

    # Botões explícitos de Decisão da Inspeção Visual: [✓ APROVAR -> PALETE] e [✗ REPROVAR -> REFUGO]
    approve_rect = cv.create_rectangle(412, 456, 582, 486, fill="#064e3b", outline="#10b981", width=2)
    approve_txt  = cv.create_text(497, 471, text="✓ APROVAR (PALETE)", font=("Segoe UI", 8, "bold"), fill="#ecfdf5")
    canvas_btns.append((approve_rect, approve_txt, 412, 456, 582, 486, state.approve_inspected_piece))

    reject_rect = cv.create_rectangle(590, 456, 758, 486, fill="#7f1d1d", outline="#ef4444", width=2)
    reject_txt  = cv.create_text(674, 471, text="✗ REPROVAR (REFUGO)", font=("Segoe UI", 8, "bold"), fill="#fef2f2")
    canvas_btns.append((reject_rect, reject_txt, 590, 456, 758, 486, state.reject_inspected_piece))

    # Contadores separados por modelo (W12 / W22) e por destino (Palete / Refugo)
    counters_w22_id = cv.create_text(
        24, 504, text="W22 (Carcaça · Est. Esquerda) -> Palete: 0 | Refugo: 0",
        anchor="w", font=("Consolas", 8, "bold"), fill="#60a5fa"
    )
    counters_w12_id = cv.create_text(
        W - 24, 504, text="W12 (Flange · Est. Direita) -> Palete: 0 | Refugo: 0",
        anchor="e", font=("Consolas", 8, "bold"), fill="#fbbf24"
    )

    # ==================== BARRA DE STATUS E TELEMETRIA PWM ====================
    cv.create_polygon(
        24, 526, W - 24, 526, W - 14, 536, W - 14, 556, 14, 556, 14, 536,
        fill="#161a22", outline="#333a48", width=1
    )
    hw_status_id = cv.create_text(
        26, 541, text="RFID SETUP: SETUP #W22 · Usinagem Carcaça Aletada",
        anchor="w", font=("Consolas", 8, "bold"), fill="#4ade80"
    )
    mode_badge_id = cv.create_text(
        W - 26, 541, text="CICLO #1 · ETAPA 1/7", anchor="e", font=("Consolas", 8, "bold"), fill="#38bdf8"
    )

    GX0, GY0, GX1, GY1 = 14, 562, W - 14, H - 10
    GW, GH = GX1 - GX0, GY1 - GY0
    cv.create_rectangle(GX0, GY0, GX1, GY1, fill="#080a0d", outline="#2d333f", width=1)
    for gy in range(GY0 + 20, GY1, 20):
        cv.create_line(GX0 + 1, gy, GX1 - 1, gy, fill="#12161f")
    for gx in range(GX0 + 30, GX1, 30):
        cv.create_line(gx, GY0 + 1, gx, GY1 - 1, fill="#12161f")

    cv.create_text(GX0 + 8, GY0 + 10, text="Min: 544 us   Max: 2400 us", anchor="w", font=("Consolas", 7), fill="#64748b")
    cv.create_text(GX1 - 8, GY0 + 10, text="TELEMETRIA DE PULSO DAS JUNTAS (J1..J4)", anchor="e", font=("Consolas", 7, "bold"), fill="#94a3b8")

    trace_colors = ["#ef4444", "#38bdf8", "#a855f7", "#10b981"]
    trace_lines = [cv.create_line(GX0, (GY0 + GY1) // 2, GX1, (GY0 + GY1) // 2, fill=c, width=1.5) for c in trace_colors]

    def on_canvas_down(event):
        x, y = event.x, event.y
        for idx, (_, _, sy, _, _, _, _) in enumerate(slider_items):
            if SX0 - 10 <= x <= SX1 + 10 and sy - 10 <= y <= sy + 18:
                active_slider["idx"] = idx
                set_slider_from_x(idx, x)
                return
        for rid, tid, bx0, by0, bx1, by1, bcmd in canvas_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                bcmd()
                return

    def on_canvas_drag(event):
        if active_slider["idx"] is not None:
            set_slider_from_x(active_slider["idx"], event.x)

    def on_canvas_up(event):
        active_slider["idx"] = None

    cv.bind("<Button-1>", on_canvas_down)
    cv.bind("<B1-Motion>", on_canvas_drag)
    cv.bind("<ButtonRelease-1>", on_canvas_up)

    def sync_gui():
        if not state.running:
            return

        degs = state.smoothed_deg
        pulses = []
        ticks = []
        for i in range(4):
            pus, tk_val = deg_to_pca9685(degs[i], state.pwm_freq_hz)
            pulses.append(pus)
            ticks.append(tk_val)
            pulse_history[i].append(pus)

        update_dial_pointer(ptr_j1, LCX, LCY, DR, degs[0])
        update_dial_pointer(ptr_j2, LCX, LCY, DR, degs[1])
        update_dial_pointer(ptr_j3, RCX, RCY, DR, degs[2])
        update_dial_pointer(ptr_j4, RCX, RCY, DR, degs[3])

        cv.itemconfig(l_top_deg, text=f"{degs[0]:+5.1f}°")
        cv.itemconfig(l_top_us, text=f"{pulses[0]:4.0f}us")
        cv.itemconfig(l_bot_deg, text=f"{degs[1]:+5.1f}°")
        cv.itemconfig(l_bot_us, text=f"{pulses[1]:4.0f}us")

        cv.itemconfig(r_top_deg, text=f"{degs[2]:+5.1f}°")
        cv.itemconfig(r_top_us, text=f"{pulses[2]:4.0f}us")
        cv.itemconfig(r_bot_deg, text=f"{degs[3]:+5.1f}°")
        cv.itemconfig(r_bot_us, text=f"{pulses[3]:4.0f}us")

        vals_now = [degs[0], degs[1], degs[2], degs[3], state.max_deg_per_sec]
        for idx, (lo, hi, sy, val_id, fill_id, knob_id, _) in enumerate(slider_items):
            v = vals_now[idx]
            ratio = max(0.0, min(1.0, (v - lo) / max(1e-6, hi - lo)))
            kx = SX0 + ratio * SW
            cv.coords(fill_id, SX0 + 1, sy + 2, kx, sy + 8)
            cv.coords(knob_id, kx - 6, sy - 3, kx + 6, sy + 13)
            if idx < 4:
                cv.itemconfig(val_id, text=f"{v:+5.1f}° | T:{ticks[idx]:3d}")
            else:
                cv.itemconfig(val_id, text=f"{v:3.0f} °/s")

        lc = state.loop_ctrl
        cur_st = lc.current_stage if state.auto_loop else 0
        for st_num, rect_id, title_id, sub_id, st_col, *_ in stage_boxes:
            if st_num == cur_st:
                hilite = st_col
                status_tag = "● ATIVA"
                if st_num == 6 and lc.waiting_verdict:
                    hilite = "#d97706"
                    status_tag = "⏸ ESCOLHA!"
                elif st_num == 7:
                    hilite = "#10b981" if lc.verdict_approved else "#ef4444"
                cv.itemconfig(rect_id, fill=hilite, outline="#f8fafc", width=2)
                cv.itemconfig(title_id, fill="#ffffff")
                cv.itemconfig(sub_id, fill="#f1f5f9", text=status_tag)
            else:
                cv.itemconfig(rect_id, fill="#181d26", outline="#334155", width=1.5)
                cv.itemconfig(title_id, fill="#94a3b8")
                cv.itemconfig(sub_id, fill="#64748b", text=f"Etapa {st_num}/7")

        cv.itemconfig(
            active_info_id,
            text=f"MODELO ATIVO: {lc.active_model} ({lc.active_conveyor_name})  |  EM EXECUÇÃO: {lc.active_equipment}"
        )
        dest_col = "#facc15"
        if lc.verdict_approved is True:
            dest_col = "#4ade80"
        elif lc.verdict_approved is False:
            dest_col = "#f87171"
        cv.itemconfig(dest_info_id, text=f"DESTINO: {lc.indicated_destination}", fill=dest_col)

        cv.itemconfig(live_step_desc_id, text=lc.status_text)
        cv.itemconfig(auto_mod_txt, text=f"MODO: {lc.selected_model_mode}")

        # Destaque visual nos botões de Aprovar/Reprovar quando a etapa 6 pausa aguardando decisão
        if lc.waiting_verdict:
            cv.itemconfig(approve_rect, fill="#059669", outline="#6ee7b7", width=2.5)
            cv.itemconfig(reject_rect,  fill="#dc2626", outline="#fca5a5", width=2.5)
        else:
            cv.itemconfig(approve_rect, fill="#064e3b", outline="#10b981", width=1.5)
            cv.itemconfig(reject_rect,  fill="#450a0a", outline="#ef4444", width=1.5)

        s_w22 = lc.stats["W22"]
        s_w12 = lc.stats["W12"]
        cv.itemconfig(
            counters_w22_id,
            text=f"W22 (Carcaça · Est. Esquerda) -> Palete: {s_w22['palete']}  |  Refugo: {s_w22['refugo']}"
        )
        cv.itemconfig(
            counters_w12_id,
            text=f"W12 (Flange · Est. Direita) -> Palete: {s_w12['palete']}  |  Refugo: {s_w12['refugo']}"
        )

        loop_rect, loop_txt = canvas_btns[1][0], canvas_btns[1][1]
        if state.auto_loop:
            cv.itemconfig(loop_rect, fill="#0284c7", outline="#38bdf8")
            cv.itemconfig(loop_txt, text="PAUSAR")
            badge_txt = f"CICLO #{lc.cycle_count} · {lc.active_model} · ETAPA {cur_st}/7"
            if lc.waiting_verdict:
                badge_txt = f"AGUARDANDO VEREDITO ({lc.active_model})"
            cv.itemconfig(mode_badge_id, text=badge_txt, fill="#facc15" if lc.waiting_verdict else "#38bdf8")
        else:
            cv.itemconfig(loop_rect, fill="#1f242f", outline="#475569")
            cv.itemconfig(loop_txt, text="INICIAR")
            cv.itemconfig(mode_badge_id, text="PAUSADO / MANUAL", fill="#94a3b8")

        cv.itemconfig(
            hw_status_id,
            text=f"LEITOR RFID ÚNICO -> {lc.active_setup_name}",
            fill="#38bdf8" if lc.active_model == "W22" else "#fbbf24",
        )

        for i in range(4):
            pts = []
            hist = pulse_history[i]
            n_pts = len(hist)
            for k, pus in enumerate(hist):
                px = GX0 + 4 + (k / max(1, n_pts - 1)) * (GW - 8)
                norm = (pus - MG90_MIN_US) / (MG90_MAX_US - MG90_MIN_US)
                py = (GY1 - 6) - norm * (GH - 24)
                pts.extend((px, py))
            if len(pts) >= 4:
                cv.coords(trace_lines[i], *pts)

        state.gui_dirty = False

    def on_close():
        state.running = False

    root.protocol("WM_DELETE_WINDOW", on_close)
    return root, sync_gui


def main():
    parser = argparse.ArgumentParser(description="Simulador Didático da Célula CNC Automática (W12 & W22)")
    parser.add_argument("--desafio", action="store_true", help="Inicia o ciclo didático da célula CNC automaticamente")
    parser.add_argument("--port", type=str, default="", help="Parâmetro mantido por compatibilidade (simulação visual local)")
    parser.add_argument("--no-gui", action="store_true", help="Executa sem o painel lateral Tkinter")
    parser.add_argument("--duration", type=float, default=0.0, help="Tempo máximo em segundos (0 = ilimitado)")
    parser.add_argument("xml", nargs="?", default=XML_DEFAULT, help="Caminho para o modelo MJCF (padrão: models/arm.xml)")
    args = parser.parse_args()

    xml_path = os.path.abspath(args.xml)
    model = mujoco.MjModel.from_xml_path(xml_path)
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)

    state = SimuladorState(model, data, start_desafio=args.desafio, serial_port=args.port)

    STEP_KEY_DEG = 2.5

    def key_callback(keycode: int):
        if keycode in (ord("L"), ord("l")):
            state.set_mode(not state.auto_loop)
            print(f"[Célula CNC] Ciclo Automático: {'EM EXECUÇÃO' if state.auto_loop else 'PAUSADO'}")
        elif keycode in (ord("A"), ord("a")):
            state.approve_inspected_piece()
            print(f"[Visão Computacional] Peça {state.loop_ctrl.active_model} APROVADA -> Destino: Palete!")
        elif keycode in (ord("X"), ord("x")):
            state.reject_inspected_piece()
            print(f"[Visão Computacional] Peça {state.loop_ctrl.active_model} REPROVADA -> Destino: Lixeira/Refugo!")
        elif keycode in (ord("N"), ord("n")):
            state.next_flow_stage()
            print(f"[Célula CNC] Etapa atual: {state.loop_ctrl.current_stage}/7")
        elif keycode in (ord("M"), ord("m"), ord("V"), ord("v")):
            state.loop_ctrl.cycle_model_selector()
            print(f"[Leitor RFID] Seletor de modelo: {state.loop_ctrl.selected_model_mode}")
        elif keycode in (ord("R"), ord("r")):
            state.loop_ctrl.jump_to_stage(1)
            print("[Célula CNC] Ciclo reiniciado na Etapa 1 (Leitor RFID).")
        elif keycode in (ord("G"), ord("g")):
            state.move_to_ball_ik()
        elif keycode in (ord("0"), ord("Z"), ord("z")):
            state.reset_zero_mockup()
        elif keycode == ord("1"):
            state.set_mode(False)
            state.manual_target_deg[0] -= STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("2"):
            state.set_mode(False)
            state.manual_target_deg[0] += STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("3"):
            state.set_mode(False)
            state.manual_target_deg[1] -= STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("4"):
            state.set_mode(False)
            state.manual_target_deg[1] += STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("5"):
            state.set_mode(False)
            state.manual_target_deg[2] -= STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("6"):
            state.set_mode(False)
            state.manual_target_deg[2] += STEP_KEY_DEG
            state.gui_dirty = True
        elif keycode == ord("7"):
            state.set_mode(False)
            state.manual_target_deg[3] -= 2.0
            state.gui_dirty = True
        elif keycode == ord("8"):
            state.set_mode(False)
            state.manual_target_deg[3] += 2.0
            state.gui_dirty = True

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    print("=" * 78)
    print("CÉLULA CNC DIDÁTICA — SIMULAÇÃO 3D DE PROCESSO (MODELOS W22 & W12)")
    print("=" * 78)
    print("Configuração da Célula:")
    print("  - Esteira da Esquerda : Exclusiva para o modelo W22 (Carcaça de motor)")
    print("  - Esteira da Direita  : Exclusiva para o modelo W12 (Peça flangeada distinta)")
    print("  - Único Leitor RFID   : Identifica W12/W22 e carrega o setup correspondente")
    print("  - Inspeção Visual     : Pausa obrigatória para escolha [Aprovar] ou [Reprovar]")
    print("  - Triagem Final       : Aprovada -> Palete | Reprovada -> Lixeira de Refugo")
    print("-" * 78)
    print("Comandos no Painel ou Teclado (Janela 3D):")
    print("  [A]   ✓ APROVAR peça inspecionada (leva para o Palete)")
    print("  [X]   ✗ REPROVAR peça inspecionada (leva para a Lixeira/Refugo)")
    print("  [L]   Iniciar / Pausar o ciclo")
    print("  [N]   Avançar etapa (respeita a pausa obrigatória de veredito na Etapa 6)")
    print("  [M]   Alternar modelo de entrada (AUTO / W22 Esteira Esq. / W12 Esteira Dir.)")
    print("  [R]   Reiniciar ciclo na Etapa 1")
    print("=" * 78, flush=True)

    with mujoco.viewer.launch_passive(model, data, key_callback=key_callback) as viewer:
        viewer.cam.lookat[:] = [0.025, 0.055, 0.065]
        viewer.cam.distance = 0.68
        viewer.cam.azimuth = 90
        viewer.cam.elevation = -38
        viewer.opt.flags[mujoco.mjtVisFlag.mjVIS_INERTIA] = 0
        viewer.opt.geomgroup[4] = 0
        viewer.opt.sitegroup[4] = 0

        tk_root = None
        sync_gui = None
        if not args.no_gui:
            try:
                tk_root, sync_gui = create_tk_panel(state)
            except Exception as e:
                print(f"[Aviso] Painel Tkinter indisponível ({e}); usando apenas a janela 3D do MuJoCo.")

        t_start = time.time()
        last_wall = t_start
        dt_phys = model.opt.timestep

        while viewer.is_running() and state.running:
            now = time.time()
            if args.duration > 0 and (now - t_start) >= args.duration:
                break

            elapsed = min(0.05, now - last_wall)
            last_wall = now
            steps = max(1, int(round(elapsed / dt_phys)))

            for _ in range(steps):
                state.step_controller(dt_phys)
                mujoco.mj_step(model, data)

            viewer.opt.flags[mujoco.mjtVisFlag.mjVIS_INERTIA] = 0
            viewer.opt.geomgroup[4] = 0
            viewer.opt.sitegroup[4] = 0
            viewer.sync()

            if tk_root is not None and sync_gui is not None:
                try:
                    sync_gui()
                    tk_root.update_idletasks()
                    tk_root.update()
                except Exception:
                    state.running = False
                    break

            time.sleep(0.012)

        state.esp32.disconnect()
        if tk_root is not None:
            try:
                tk_root.destroy()
            except Exception:
                pass
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    main()

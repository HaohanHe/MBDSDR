# SPDX-License-Identifier: MIT
"""
celestial_geometry.py — Celestial sphere projection & coordinate transform system.

依据公开球面天文与坐标变换标准独立实现
=============================================
本模块实现天球投影与坐标变换链, 全部用 numpy 向量化运算。
不依赖 astropy; 时间框架接受 Julian Date (可由 skyfield 等提供)。

坐标约定:
  - 所有方向向量均为单位球面上的 Vec3d = np.array([x, y, z])
  - J2000 赤道惯性系 (ICRS): **+y 指向北天极, +x 指向春分点, -z 指向赤经 6h**
    （与 ``vec_from_radec`` 的实际公式一致；这组基的行列式为 -1，是**左手系**，
      2026-11-06 更正：旧注释写成 "+y=赤经6h, +z=北天极"（右手系），与代码相反，
      正是岁差矩阵误用右手式 rot_x 的根源）
  - 地平系 (alt/az): +x=北, +y=东, +z=天底 (nadir); 投影视方向为 -z (天顶)
    -> az = atan2(y, x), alt = asin(-z / |v|)

坐标变换链:
  J2000 (ICRS)
    --precession P (Vondrak/Capitaine 2011, IAU2006)
    --nutation N (IAU2000B abridged)
  -> 赤道坐标 (当前春分点/赤道)
    --local rotation R = Rz(LST+lon) * Ry(90-lat)
  -> 地平坐标 (az/alt)
    --projector (stereographic / orthographic / azimuthal equidistant)
  -> 屏幕 (x, y)

投影实现：stereographic / orthographic / azimuthal equidistant 三种常用天球投影。

Stellarium 仅作为技术参考与致谢，本模块未包含其源代码。
"""

from __future__ import annotations

import math
import numpy as np

__all__ = [
    # 常量
    "DEG", "RAD2DEG", "J2000", "AU",
    # 角度/向量工具
    "deg2rad", "rad2deg", "normalize", "vec_from_radec", "radec_from_vec",
    "vec_from_azalt", "azalt_from_vec",
    # 旋转矩阵
    "rot_x", "rot_y", "rot_z",
    # 时间
    "gmst",
    # 岁差/章动
    "precession_matrix", "nutation_angles_2000b", "obliquity",
    # 地面站
    "GroundStation",
    # 坐标变换
    "j2000_to_equinox_of_date", "equinox_of_date_to_j2000",
    "equatorial_to_altaz", "altaz_to_equatorial",
    "j2000_to_altaz", "altaz_to_j2000",
    # 投影
    "StereographicProjection", "OrthographicProjection", "AzimuthalEquidistantProjection",
    "make_projection",
]

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
DEG: float = math.pi / 180.0
RAD2DEG: float = 180.0 / math.pi
J2000: float = 2451545.0          # Julian date of J2000.0 (TT)
AU: float = 149597870.7           # km

# J2000 黄道倾角 (IAU 2006, "mean obliquity at J2000")
EPS0: float = 84381.406 * (math.pi / (180.0 * 3600.0))  # rad ≈ 23.4392794°


# ---------------------------------------------------------------------------
# 角度 / 向量工具
# ---------------------------------------------------------------------------
def deg2rad(d: float) -> float:
    """角度 -> 弧度"""
    return float(d) * DEG


def rad2deg(r: float) -> float:
    """弧度 -> 角度"""
    return float(r) * RAD2DEG


def normalize(v: np.ndarray) -> np.ndarray:
    """单位化向量 (numpy 向量化, 支持形状 (...,3))。"""
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    n = np.where(n == 0, 1.0, n)
    return v / n


def vec_from_radec(ra: float, dec: float) -> np.ndarray:
    """赤道坐标 (ra, dec) 角度 -> 单位方向向量 (J2000 或当前赤道系, 取决于上下文)。

    逆运算: v[0]=cos(delta)*sin(alpha), v[1]=sin(delta), v[2]=-cos(delta)*cos(alpha)
    其中 alpha=ra (赤经), delta=dec (赤纬)。
    """
    ra_r = deg2rad(ra)
    dec_r = deg2rad(dec)
    cd = math.cos(dec_r)
    return np.array([cd * math.sin(ra_r),
                     math.sin(dec_r),
                     -cd * math.cos(ra_r)])


def vec_from_radec_many(ra_deg, dec_deg) -> np.ndarray:
    """批量版 vec_from_radec，返回 (..., 3) 单位方向向量。"""
    ra = np.deg2rad(np.asarray(ra_deg, dtype=float))
    dec = np.deg2rad(np.asarray(dec_deg, dtype=float))
    cos_dec = np.cos(dec)
    return np.stack((cos_dec * np.sin(ra), np.sin(dec),
                     -cos_dec * np.cos(ra)), axis=-1)


def radec_from_vec(v: np.ndarray) -> tuple[float, float]:
    """单位方向向量 -> (ra_deg, dec_deg)（与 vec_from_radec 互逆）。"""
    v = np.asarray(v, dtype=float)
    r = float(np.linalg.norm(v))
    if r == 0.0:
        return 0.0, 0.0
    ra = math.atan2(v[0], -v[2])          # alpha
    dec = math.asin(np.clip(v[1] / r, -1.0, 1.0))  # delta
    ra_deg = ra * RAD2DEG
    if ra_deg < 0:
        ra_deg += 360.0
    return ra_deg, dec * RAD2DEG


def radec_from_vec_many(vv: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """批量版 radec_from_vec（N×3 -> RA°, Dec°），与单点公式同口径。"""
    vectors = np.atleast_2d(np.asarray(vv, dtype=float))
    norm = np.linalg.norm(vectors, axis=1)
    safe = np.where(norm == 0.0, 1.0, norm)
    ra = np.arctan2(vectors[:, 0], -vectors[:, 2]) * RAD2DEG
    dec = np.arcsin(np.clip(vectors[:, 1] / safe, -1.0, 1.0)) * RAD2DEG
    ra = np.where(norm == 0.0, 0.0, ra)
    return np.mod(ra, 360.0), dec


def vec_from_azalt(az: float, alt: float) -> np.ndarray:
    """地平坐标 (az_deg, alt_deg) -> 单位方向向量。

    地平系约定: +x=北, +y=东, +z=天底。
    az = atan2(y, x), alt = asin(-z/r)。
    """
    az_r = deg2rad(az)
    alt_r = deg2rad(alt)
    ca = math.cos(alt_r)
    return np.array([ca * math.cos(az_r),     # x = north component
                     ca * math.sin(az_r),     # y = east component
                     -math.sin(alt_r)])       # z = -sin(alt) (天顶为 -z)


def azalt_from_vec(v: np.ndarray) -> tuple[float, float]:
    """单位方向向量 (地平系) -> (az_deg, alt_deg)。"""
    v = np.asarray(v, dtype=float)
    r = float(np.linalg.norm(v))
    if r == 0.0:
        return 0.0, 0.0
    az = math.atan2(v[1], v[0])               # atan2(east, north)
    alt = math.asin(np.clip(-v[2] / r, -1.0, 1.0))
    az_deg = az * RAD2DEG
    if az_deg < 0:
        az_deg += 360.0
    return az_deg, alt * RAD2DEG


def azalt_from_vec_many(vv: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """批量版 azalt_from_vec（N×3 方向向量 -> az/alt 数组）。

    与单点版同一公式（atan2(east,north) / asin(-z)）；零向量按 (0,0)，
    不产生 NaN。用于星表/DSO/星座一次批量出 az/alt，避免逐点 Python 循环。
    """
    arr = np.atleast_2d(np.asarray(vv, dtype=float))
    r = np.linalg.norm(arr, axis=1)
    zero = r == 0.0
    r_safe = np.where(zero, 1.0, r)
    az = np.degrees(np.arctan2(arr[:, 1], arr[:, 0]))
    az = np.where(az < 0.0, az + 360.0, az)
    alt = np.degrees(np.arcsin(np.clip(-arr[:, 2] / r_safe, -1.0, 1.0)))
    return (np.where(zero, 0.0, az), np.where(zero, 0.0, alt))


# ---------------------------------------------------------------------------
# 旋转矩阵 (列向量约定)
#   Rx: [[1,0,0],[0,c,s],[0,-s,c]]
#   Ry: [[c,0,-s],[0,1,0],[s,0,c]]
#   Rz: [[c,s,0],[-s,c,0],[0,0,1]]
# ---------------------------------------------------------------------------
def rot_x(angle: float) -> np.ndarray:
    """绕 x 轴旋转矩阵 (列向量约定)。"""
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[1.0, 0.0, 0.0],
                     [0.0,  c,   s ],
                     [0.0, -s,   c ]])


def rot_y(angle: float) -> np.ndarray:
    """绕 y 轴旋转矩阵 (列向量约定)。"""
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[ c,   0.0, -s ],
                     [0.0, 1.0, 0.0],
                     [ s,   0.0,  c ]])


def rot_z(angle: float) -> np.ndarray:
    """绕 z 轴旋转矩阵 (列向量约定)。"""
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[ c,   s,  0.0],
                     [-s,   c,  0.0],
                     [0.0, 0.0, 1.0]])


# ---------------------------------------------------------------------------
# 时间: 格林尼治平恒星时 (GMST)
#   (Capitaine, Wallace, Chapront 2003, A&A 412, 567, eq. 43)
# ---------------------------------------------------------------------------
def gmst(jd_ut1: float) -> float:
    """格林尼治平恒星时 GMST (度)。输入 JD 为 UT1 (即民用世界时的 Julian Date)。

    注意: 高精度应使用 TT; 此处简化用 UT 直接计算（忽略 ΔT，约 1 分钟，对演示足够）。

    **口径 C：Capitaine 2003，与 IAU 1982 是不同物理模型。** 实测与
    gmst.gmst_rad_iau1982 差 0.0145"–0.1261"（随历元漂移），属星象仪
    IAU 2006 岁差 / 章动链的一环，**绝不合并到 gmst.py**。
    """
    jd_tt = jd_ut1  # 简化: 忽略 ΔT (约 1 分钟, 对演示足够)
    t = (jd_tt - J2000) / 36525.0          # T (Julian centuries, TT)
    tu = (jd_ut1 - J2000) / 36525.0        # tu (Julian centuries, UT1)

    # UT1 当日秒数
    ut1_sec = (jd_ut1 - math.floor(jd_ut1) + 0.5) * 86400.0

    # GMST 多项式项
    s = (((-0.000000002454 * t - 0.00000199708) * t - 0.0000002926) * t
         + 0.092772110) * t * t
    s += (t - tu) * 307.4771013
    s += 8640184.79447825 * tu + 24110.5493771
    s += ut1_sec

    # 秒 -> 度 (1h = 15°, 1s 时间 = 1/15 角秒... 实际 1/240 度)
    s *= 1.0 / 240.0
    # 归一化到 [0, 360)
    s = s % 360.0
    if s < 0:
        s += 360.0
    return s


# ---------------------------------------------------------------------------
# 岁差: IAU 2006 / P03 模型 (Capitaine et al. 2003)
#   标准形式 (右手系, z=NCP): P_std = Rz(z_A) · Ry(-θ_A) · Rz(ζ_A)
# 绕**天极**的两次旋转是 Rz、中间的倾角是绕 y 轴（不是绕 x —— 见函数注释里
# 2026-11-06 的修正记录）。本模块基 y=NCP 是左手系，故还要做一次基变换。
# ---------------------------------------------------------------------------

# 标准天球基 (x=RA0h, y=RA6h, z=NCP, 右手) <- 本模块基 (x=RA0h, y=NCP, z=-RA6h, 左手)
#   v_std = S @ v_mod  ⇒  P_mod = Sᵀ · P_std · S
# 本矩阵行列式为 -1（两个基的手性不同，不是纯旋转）。用 det=+1 的近似置换
# 去代换会让天狼星 of-date 赤经再偏 2349" —— 已实测，别改成"看起来更正交"的写法。
_S_STD_FROM_MOD = np.array([[0.0, 0.0, -1.0],
                            [1.0, 0.0, 0.0],
                            [0.0, 1.0, 0.0]])


def precession_matrix(jd_tt: float) -> np.ndarray:
    """J2000 (ICRS) -> 赤道坐标(当前春分点/赤道) 的岁差矩阵 P。

    采用 IAU 2006 P03 岁差角 (Capitaine et al. 2003, eqs. 4/37/39 的三角度形式)。
    返回 3x3 旋转矩阵, v_date = P @ v_j2000。

    2026-11-06 修正（转轴错 + 基变换缺失）：此前写作
    ``rot_z(z_A) @ rot_x(-theta_A) @ rot_z(-zeta_A)``，两处错：
      1. θ_A 是**赤道与黄道的夹角**，在标准式里绕 y 轴（``Ry``），旧码用了 ``rot_x``；
      2. 本模块基 (y=NCP, -z=春分点) 行列式为 -1，是左手系，标准右手矩阵不能直接
         拿来左乘本模块向量，必须先做基变换 ``Sᵀ·P_std·S``。
    旧码在 J2000 时刻恰好等于单位阵，所以往返一致性测试查不出它；实测 2026 年
    Sirius 的 of-date 赤经偏 **+1112"（0.31°）**、赤纬偏 -628"，即整张恒星系相对
    日月/卫星/地平线转过约 0.35°（≈ 2/3 个月面直径），且随年代线性增长。

    现行实现与 skyfield 1.54 的 ``precessionlib.compute_precession``（IAU 2006 四角度
    式）对拍，1850–2132 区间最大偏差 **0.005"**；见
    ``tests/test_celestial_precession_truth.py``。
    """
    T = (jd_tt - J2000) / 36525.0

    # 岁差角 (角秒), IAU 2006 P03 标准多项式
    zeta_a = ((2.650545
               + 2306.083227 * T
               + 0.2988499 * T * T
               + 0.01801828 * T**3
               - 0.000005971 * T**4
               - 0.0000003173 * T**5)) * DEG / 3600.0

    z_a = ((-2.650545
            + 2306.077181 * T
            + 1.0927348 * T * T
            + 0.01826898 * T**3
            - 0.000028596 * T**4
            - 0.0000002904 * T**5)) * DEG / 3600.0

    theta_a = ((2004.191903 * T
                - 0.4269350 * T * T
                - 0.04183110 * T**3
                - 0.000006059 * T**4
                - 0.00000014543 * T**5)) * DEG / 3600.0

    # 标准 IAU 2006 三角度式（右手基：x=RA0h, y=RA6h, z=NCP）：
    #   P_std = Rz(z_A) · Ry(-θ_A) · Rz(ζ_A)
    # 本模块的 rot_* 自身即右手矩阵的转置（左手系），故 Rz_std(a)=rot_z(-a)、
    # Ry_std(a)=rot_y(-a)；代入后 ζ_A 与 z_A 的符号都已吸收进调用里。
    P_std = rot_z(-z_a) @ rot_y(theta_a) @ rot_z(-zeta_a)
    # 基变换：左手系模块基 ← 标准右手基
    P = _S_STD_FROM_MOD.T @ P_std @ _S_STD_FROM_MOD
    return P


def obliquity(jd_tt: float) -> float:
    """当前平黄赤交角 ε_A (rad)，IAU 2006 P03 一次项。

        ε_A = 84381.406" − 46.836769"·T   (T = TT 儒略世纪)
        dε/dT = −46.836769 / 206264.806 ≈ −2.2707e-4 rad/century

    只取一次项，高阶项与完整 IAU2000A 章动序列未实现；**不宣称 mas 级精度**，
    够 UI 天球显示用，不用于精确指向 / 定轨 / 过境结论。

    2026-11 修正：此前写作 ``EPS0 - 0.0000003439 * T``，换算仅
    0.071"/century，比标准量级小约 660 倍；注释却写 46.8"/century，自相矛盾。
    """
    T = (jd_tt - J2000) / 36525.0
    return EPS0 - (46.836769 / 206264.806) * T


# ---------------------------------------------------------------------------
# 章动: IAU 2000B 简化模型 (7 个主项)
#   N = Rx(eps_A)*Rz(-dpsi)*Rx(-eps_A-deps)
# ---------------------------------------------------------------------------
def nutation_angles_2000b(jd_tt: float) -> tuple[float, float]:
    """返回 (delta_psi, delta_eps) 章动角 (rad)。

    IAU 2000B **简化主项模型**：只取最大的几项正弦/余弦项，不是完整 77 项，
    也未做 IAU2000A 的补充项与周期外推。用于 UI 天球显示足够，
    **不宣称 1 mas 精度**，不用于精确指向 / 定轨 / 过境结论。
    参考：McCarthy & Luzum 2003, Cel.Mech.Dyn.Astr. 85:37-49。

    2026-11 修正（单位错误）：系数表里的 -17.2066 等数值是**角秒**量级
    （IAU2000B 主项 Δψ ≈ -17.2"），旧代码却按 ``0.0001 角秒`` 缩放，
    结果 dpsi 只有 0.0003"、章动矩阵 N 与单位阵之差仅 1.5e-9 rad，
    等于**章动完全没生效**。现按角秒换算。
    """
    T = (jd_tt - J2000) / 36525.0

    # 月球平升交点黄经 Ω (rad)
    Omega = (125.04452 - 1934.136261 * T) * DEG
    # 太阳平近点角 l (太阳)
    l_sun = (357.52910 + 35999.05030 * T) * DEG
    # 月球平近点角 l
    l_mon = (134.96340 + 477198.89108 * T) * DEG
    # 月球平升交点角距 F
    F = (93.27295 + 483202.017523 * T) * DEG
    # 太阳平角距 D
    D = (297.85036 + 445267.111480 * T) * DEG

    # IAU 2000B 主项（本简化模型只保留最大的几项；系数单位 = 角秒 arcsec）
    # 完整 IAU2000B 表有 77 项，这里不是全量表，勿据此宣称 mas 级精度。
    dp = 0.0
    de = 0.0
    # 项格式: (角度组合系数 l, l', F, D, Ω, dpsi[arcsec], deps[arcsec])
    # l=l_mon（月球平近点角）, l'=l_sun（太阳平近点角）
    terms = [
        (0, 0, 0, 0, 1, -17.2066,  0.0000),
        (0, 0, 2, 0, 2, -1.3170,   0.5774),
        (0, 0, 2, 0, 1, -0.2276,   0.0977),
        (0, 0, 2, 0, 0,  0.2074,   0.0),
        (0, 1, 0, 0, 0,  0.1478,   0.0),
        (1, 0, 0, 0, 0,  0.1299,   0.0),
    ]
    for (al, als, aF, aD, aOm, cdpsi, cdeps) in terms:
        arg = al * l_mon + als * l_sun + aF * F + aD * D + aOm * Omega
        dp += cdpsi * math.sin(arg)
        de += cdeps * math.cos(arg)

    # 系数是角秒 -> rad
    dp_r = dp * DEG / 3600.0
    de_r = de * DEG / 3600.0
    return dp_r, de_r


def nutation_matrix(jd_tt: float) -> np.ndarray:
    """章动矩阵 N:
       N = Rx(eps_A) * Rz(-deltaPsi) * Rx(-eps_A - deltaEps)
    """
    eps_a = obliquity(jd_tt)
    dpsi, deps = nutation_angles_2000b(jd_tt)
    N = rot_x(eps_a) @ rot_z(-dpsi) @ rot_x(-eps_a - deps)
    return N


# ---------------------------------------------------------------------------
# 地面站
# ---------------------------------------------------------------------------
class GroundStation:
    """观测者地面站。

    - longitude: 东经为正, 度
      - latitude:  北纬为正, 度
      - altitude:   海拔, 米
      - timezone:   IANA 时区名 (仅记录, 不参与数学计算)

    关键旋转 (θ = 本地恒星时, φ = 纬度, 均为弧度):
      E(东)   = (-cosθ,        0,      -sinθ)
      Z(天顶) = ( cosφ·sinθ,  sinφ,  -cosφ·cosθ)
      N(北)   = Z × E
      地平->赤道 = [N | E | -Z] (列),  赤道->地平 = 其转置。
    """

    def __init__(self, longitude_deg: float, latitude_deg: float,
                 elevation_m: float = 0.0, name: str = "", timezone: str = "UTC"):
        self.longitude = float(longitude_deg)    # 度, 东正
        self.latitude = float(latitude_deg)      # 度, 北正
        self.elevation = float(elevation_m)      # 米
        self.name = name
        self.timezone = timezone

    # -- 本地旋转矩阵 -------------------------------------------------------
    def altaz_to_equatorial_matrix(self, jd_ut1: float) -> np.ndarray:
        """地平系 -> 当前赤道系 旋转矩阵。

        地平系基 (x=北, y=东, z=天底) 在当前赤道系 (y=NCP) 中的表达:
          E = (cosθ, 0, sinθ),  Z = (cosφ·sinθ, sinφ, -cosφ·cosθ),
          N = Z×E,  矩阵列 = [N, E, -Z]。
        校验: 北天极 (0,1,0) 经转置后到 (cosφ, 0, -sinφ) = alt=φ 正北。

        2026-11-06 修正: E 旧值是 ``(-cosθ, 0, -sinθ)``, 与本模块自己的
        赤道基 (y=NCP, -z=春分点) 差一个符号 —— 数值对拍 x/z 与标准天文
        方位一致、y(东) 恰好相反, 即旧实现把"东"算成了"西"。方位角 Az
        自北向东增, 东向分量取负会让所有 az 镜像。北向 N = Z×E 与 zenith
        均未受影响 (两者一起变号会抵消), 所以只改这一处。
        """
        theta = deg2rad(gmst(jd_ut1) + self.longitude)   # 本地恒星时 (弧度)
        phi = deg2rad(self.latitude)
        east = np.array([math.cos(theta), 0.0, math.sin(theta)])
        zenith = np.array([math.cos(phi) * math.sin(theta),
                           math.sin(phi),
                           -math.cos(phi) * math.cos(theta)])
        # 注意手性: 本模块赤道基 (y=NCP, -z=春分点) 的行列式为 -1,
        # 直接 Z×E 得到的是「南」。用 E×Z 补偿一次, 得真正的北向。
        north = np.cross(east, zenith)
        return np.column_stack([north, east, -zenith])

    def equatorial_to_altaz_matrix(self, jd_ut1: float) -> np.ndarray:
        """当前赤道系 -> 地平系 旋转矩阵 (上式的转置)。
        """
        return self.altaz_to_equatorial_matrix(jd_ut1).T

    def __repr__(self) -> str:
        return (f"GroundStation({self.name!r}, lon={self.longitude:.4f}°, "
                f"lat={self.latitude:.4f}°, alt={self.elevation:.0f}m)")


# ---------------------------------------------------------------------------
# 完整坐标变换链
# ---------------------------------------------------------------------------
def j2000_to_equinox_of_date(v_j2000: np.ndarray, jd_tt: float,
                             apply_nutation: bool = True) -> np.ndarray:
    """J2000 (ICRS) -> 赤道坐标(当前春分点/赤道)。

    即先岁差 P, 再章动 N。
    """
    P = precession_matrix(jd_tt)
    v = P @ np.asarray(v_j2000, dtype=float)
    if apply_nutation:
        N = nutation_matrix(jd_tt)
        v = N @ v
    return v


def equinox_of_date_to_j2000(v_eq: np.ndarray, jd_tt: float,
                             apply_nutation: bool = True) -> np.ndarray:
    """赤道坐标(当前) -> J2000 (逆变换)。"""
    P = precession_matrix(jd_tt)
    v = np.asarray(v_eq, dtype=float)
    if apply_nutation:
        N = nutation_matrix(jd_tt)
        v = N.T @ v
    v = P.T @ v
    return v


def equatorial_to_altaz(v_eq: np.ndarray, station: GroundStation,
                        jd_ut1: float) -> np.ndarray:
    """赤道坐标(当前春分点) -> 地平坐标。"""
    R = station.equatorial_to_altaz_matrix(jd_ut1)
    return R @ np.asarray(v_eq, dtype=float)


def altaz_to_equatorial(v_altaz: np.ndarray, station: GroundStation,
                       jd_ut1: float) -> np.ndarray:
    """地平坐标 -> 赤道坐标(当前春分点)。"""
    R = station.altaz_to_equatorial_matrix(jd_ut1)
    return R @ np.asarray(v_altaz, dtype=float)


def j2000_to_altaz(v_j2000: np.ndarray, station: GroundStation,
                   jd_ut1: float, jd_tt: float | None = None,
                   apply_nutation: bool = True) -> np.ndarray:
    """完整链: J2000 -> 当前赤道 -> 地平。"""
    if jd_tt is None:
        jd_tt = jd_ut1
    v_eq = j2000_to_equinox_of_date(v_j2000, jd_tt, apply_nutation)
    v_altaz = equatorial_to_altaz(v_eq, station, jd_ut1)
    return v_altaz


def j2000_to_altaz_many(vv_j2000: np.ndarray, station: GroundStation,
                        jd_ut1: float, jd_tt: float | None = None,
                        apply_nutation: bool = True) -> np.ndarray:
    """批量版 j2000_to_altaz（N×3 -> N×3）。

    岁差/章动/地平旋转矩阵每帧只建一次，再一次性左乘整张星表；
    与单点版同一条链（P·N·R），不另写几何。N=1 时也返回 2D。
    """
    if jd_tt is None:
        jd_tt = jd_ut1
    vv = np.atleast_2d(np.asarray(vv_j2000, dtype=float))
    P = precession_matrix(jd_tt)
    vv = vv @ P.T
    if apply_nutation:
        N = nutation_matrix(jd_tt)
        vv = vv @ N.T
    R = station.equatorial_to_altaz_matrix(jd_ut1)
    return vv @ R.T


def altaz_to_j2000(v_altaz: np.ndarray, station: GroundStation,
                   jd_ut1: float, jd_tt: float | None = None,
                   apply_nutation: bool = True) -> np.ndarray:
    """完整链(逆): 地平 -> 当前赤道 -> J2000。"""
    if jd_tt is None:
        jd_tt = jd_ut1
    v_eq = altaz_to_equatorial(v_altaz, station, jd_ut1)
    v_j2000 = equinox_of_date_to_j2000(v_eq, jd_tt, apply_nutation)
    return v_j2000


def altaz_to_j2000_many(vv_altaz: np.ndarray, station: GroundStation,
                        jd_ut1: float, jd_tt: float | None = None,
                        apply_nutation: bool = True) -> np.ndarray:
    """批量版 altaz_to_j2000（N×3 -> N×3），矩阵只构建一次。"""
    if jd_tt is None:
        jd_tt = jd_ut1
    vv = np.atleast_2d(np.asarray(vv_altaz, dtype=float))
    vv = vv @ station.altaz_to_equatorial_matrix(jd_ut1).T
    if apply_nutation:
        vv = vv @ nutation_matrix(jd_tt)
    return vv @ precession_matrix(jd_tt)


# ---------------------------------------------------------------------------
# 投影类
#
# 投影在 forward() 中把 3D 单位向量 (视方向为 -z) 映射到归一化的 2D 坐标
# (x, y), 再由调用方按视场缩放到屏幕像素。这里我们直接输出归一化坐标。
#
# 视方向约定: v[2] < 0 = 可见 (天顶方向); v[2] > 0 = 背面。
# ---------------------------------------------------------------------------
class _BaseProjection:
    """投影基类: 定义 forward / backward 接口。

    子类实现 _forward(v3) -> (x, y) 和 _backward(x, y) -> v3。
    输入 v3 为地平系(或任意方位角对称系)的单位方向向量。
    """

    name: str = "base"
    max_fov_deg: float = 360.0

    def _forward(self, v: np.ndarray) -> tuple[float, float]:
        raise NotImplementedError

    def _backward(self, x: float, y: float) -> np.ndarray:
        raise NotImplementedError

    # -- 屏幕像素缩放 -------------------------------------------------------
    # 不同投影的归一化坐标量纲不同:
    #   - 等距方位投影: 归一化坐标 = 与中心的角距离(弧度)
    #   - 透视投影:     归一化坐标 = tan(off-axis angle)
    # 故每投影自行把"半视场角"映射到 min_dim/2 像素。
    def screen_scale(self, min_dim_px: float, fov_deg: float) -> float:
        """返回 每 1 单位归一化坐标 对应的屏幕像素数。

        默认 = 等距方位投影: 归一化坐标是弧度, 半视场角 -> min_dim/2,
        故 scale = min_dim / fov_rad (与历史 _pixel_per_rad 一致)。
        """
        if min_dim_px <= 0:
            return 1.0
        return min_dim_px / deg2rad(fov_deg)

    # -- 有效性域（三层判定的第 2、3 层）------------------------------------
    # 参考 aladin-lite（LGPLv3）`math/projection/domain/` 的 ProjDef 思路，
    # **只读思路、代码重写**：那里把「投影在画面上的有效区域」写成有符号距离
    # 函数（sdf <= 0 为域内），越界顶点沿方向推回边界。
    #
    # 我们沿用同一分层，但判据放在本仓已有的归一化坐标上：
    #   1. `is_valid_vec`：这个 3D 视方向有没有屏幕坐标（相机背后 / 对跖点）；
    #   2. `domain_sdf` / `is_in_domain`：有了坐标之后，它在不在投影的
    #      有效域里（正射是单位圆盘、等距方位是半径 π 的圆盘；透视/球极
    #      的有限坐标处处有效）。
    # 绘制层据此「裁剪到边界」，而不是把整条线丢掉。
    def domain_sdf(self, x_n: float, y_n: float) -> float:
        """归一化屏幕坐标到有效域的有符号距离（``<= 0`` 表示域内）。

        默认全平面有效：有限坐标都有定义（透视/球极）。
        """
        return -math.inf

    def is_in_domain(self, x_n: float, y_n: float) -> bool:
        """归一化屏幕坐标是否落在本投影的有效域内（唯一判据）。"""
        return self.domain_sdf(x_n, y_n) <= 0.0

    def is_valid_vec(self, v: np.ndarray) -> bool:
        """视空间单位方向是否有屏幕坐标（相机背后/对跖点 -> False）。"""
        x, y = self._forward(np.asarray(v, dtype=float))
        return math.isfinite(x) and math.isfinite(y)

    def validity_mask(self, vv) -> np.ndarray:
        """批量版 ``is_valid_vec``（子类给解析式，避免逐点 Python 循环）。"""
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        return np.array([self.is_valid_vec(v) for v in arr], dtype=bool)

    # -- 对外接口 (接受 az/alt 角度或 Vec3d) --------------------------------
    def project_azalt(self, az_deg: float, alt_deg: float) -> tuple[float, float]:
        """(az, alt) 度 -> 归一化屏幕坐标 (x, y)。"""
        v = vec_from_azalt(az_deg, alt_deg)
        return self._forward(v)

    def unproject_azalt(self, x: float, y: float) -> tuple[float, float]:
        """归一化屏幕坐标 (x, y) -> (az, alt) 度。"""
        v = self._backward(x, y)
        return azalt_from_vec(v)

    def project_vec(self, v: np.ndarray) -> tuple[float, float]:
        return self._forward(np.asarray(v, dtype=float))

    def project_vec_many(self, vv) -> tuple[np.ndarray, np.ndarray]:
        """批量正投影。

        默认逐点复用 `_forward`——**不另写一套几何**；有解析批量式的子类
        （透视/立体）再覆盖，但结果必须与 `_forward` 一致（见可逆性测试）。
        """
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        xs = np.empty(len(arr), dtype=float)
        ys = np.empty(len(arr), dtype=float)
        for i, v in enumerate(arr):
            xs[i], ys[i] = self._forward(v)
        return xs, ys

    def unproject_vec(self, x: float, y: float) -> np.ndarray:
        return self._backward(x, y)


class StereographicProjection(_BaseProjection):
    """球极投影 (Stereographic)。

      forward:  h = 0.5*(r - v[2]);  f = 1/h;  x = v[0]*f, y = v[1]*f
      backward: lqq = 0.25*(x²+y²); v[2] = lqq-1;  v /= (lqq+1)

    从南极点 (v[2]>0 侧) 投影到切平面; 保角但不保面积。最大 FOV 235°。
    对跖点 (h=0) 是该投影的固有奇点：此处方向未定义，返回固定的远处
    有限点（不做 0/0），绘制端统一钳制到画布外，绝不产生 NaN/Inf。
    """

    name = "stereographic"
    max_fov_deg = 235.0
    FAR_SENTINEL = 1e6

    def _forward(self, v: np.ndarray) -> tuple[float, float]:
        r = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        h = 0.5 * (r - v[2])
        if h <= 1e-15:
            return self.FAR_SENTINEL, 0.0
        f = 1.0 / h
        return v[0] * f, v[1] * f

    def _backward(self, x: float, y: float) -> np.ndarray:
        lqq = 0.25 * (x * x + y * y)
        v = np.array([x, y, lqq - 1.0])
        v /= (lqq + 1.0)
        return v

    def is_valid_vec(self, v: np.ndarray) -> bool:
        """对跖点 (h == 0) 是球极投影的固有奇点：没有屏幕坐标。"""
        v = np.asarray(v, dtype=float)
        r = math.sqrt(float(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]))
        return 0.5 * (r - float(v[2])) > 1e-15

    def validity_mask(self, vv) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        r = np.sqrt(np.sum(arr * arr, axis=1))
        return 0.5 * (r - arr[:, 2]) > 1e-15

    def screen_scale(self, min_dim_px: float, fov_deg: float) -> float:
        """半视场角 -> min_dim/2 像素。

        离轴角 θ 的归一化半径 = 2·tan(θ/2)（中心为视图中心、对跖点发散）。
        视场边缘 θ=fov/2，故 scale = (min_dim/2) / (2·tan(fov/4))。
        fov 夹到 179.999°，tan(fov/4)≈1，不会除零；160° 全天模式
        边缘仍落在 min_dim/2。
        """
        if min_dim_px <= 0:
            return 1.0
        fov = min(max(float(fov_deg), 1e-6), 179.999)
        return (min_dim_px * 0.25) / math.tan(deg2rad(fov) * 0.25)

    def project_vec_many(self, vv) -> tuple[np.ndarray, np.ndarray]:
        """批量球极投影（解析式，与 _forward 同源）。"""
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        r = np.sqrt(np.sum(arr * arr, axis=1))
        h = 0.5 * (r - arr[:, 2])
        ok = h > 1e-15
        xs = np.full(len(arr), np.nan, dtype=float)
        ys = np.full(len(arr), np.nan, dtype=float)
        f = 1.0 / h[ok]
        xs[ok] = arr[ok, 0] * f
        ys[ok] = arr[ok, 1] * f
        xs[~ok] = self.FAR_SENTINEL
        ys[~ok] = 0.0
        return xs, ys


class OrthographicProjection(_BaseProjection):
    """正射投影 (Orthographic)。

      forward:  h = 1/r;  x = v[0]*h, y = v[1]*h;  (背面 v[2]>0 不可见)
      backward: dq = x²+y²;  v[2] = -sqrt(1-dq);  (dq>1 时截断到圆盘边缘)

    模拟从无穷远平行光投影, 只显示半个天球 (max FOV 180°)。
    """

    name = "orthographic"
    max_fov_deg = 179.999

    def _forward(self, v: np.ndarray) -> tuple[float, float]:
        # 正射只显示前半球（视轴 -z）。背面 v[2] > 0 没有画面位置：
        # 若不判，h=1/‖v‖ 会把对跖点算成 (0,0)——正中凭空多出一个点，
        # 同时背面天体被镜像叠到前半球（实测 project_vec([0,0,1])==(0,0)）。
        # 与 PerspectiveProjection 同口径：不可见返回 inf，绘制端按"不画"丢弃。
        # v[2] == 0 是天球边缘（limb，恰在 90°），仍可见。
        if v[2] > 0.0:
            return math.inf, math.inf
        r = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        h = 1.0 / r
        return v[0] * h, v[1] * h

    def project_vec_many(self, vv) -> tuple[np.ndarray, np.ndarray]:
        """批量正射（解析式）：背面保持 NaN，绝不折到圆心。"""
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        r = np.sqrt(np.sum(arr * arr, axis=1))
        ok = (arr[:, 2] <= 0.0) & (r > 1e-12)
        xs = np.full(len(arr), np.nan, dtype=float)
        ys = np.full(len(arr), np.nan, dtype=float)
        f = 1.0 / r[ok]
        xs[ok] = arr[ok, 0] * f
        ys[ok] = arr[ok, 1] * f
        return xs, ys

    def _backward(self, x: float, y: float) -> np.ndarray:
        dq = x * x + y * y
        if dq > 1.0:
            # 背面截断到圆盘边缘
            s = 1.0 / math.sqrt(dq)
            return np.array([x * s, y * s, 0.0])
        return np.array([x, y, -math.sqrt(1.0 - dq)])

    def domain_sdf(self, x_n: float, y_n: float) -> float:
        """正射有效域 = 单位圆盘（归一化半径 = sin(离轴角) <= 1）。"""
        return math.hypot(x_n, y_n) - 1.0

    def is_valid_vec(self, v: np.ndarray) -> bool:
        v = np.asarray(v, dtype=float)
        r = math.sqrt(float(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]))
        return float(v[2]) <= 0.0 and r > 1e-12

    def validity_mask(self, vv) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        r = np.sqrt(np.sum(arr * arr, axis=1))
        return (arr[:, 2] <= 0.0) & (r > 1e-12)

    def screen_scale(self, min_dim_px: float, fov_deg: float) -> float:
        """半视场角 -> min_dim/2 像素。

        正射的归一化半径 = sin(离轴角)，不是弧度（基类默认按等距方位算，
        直接用会把正射的星点整体压缩、边缘挤成一条）。视场边缘 θ=fov/2，
        故 scale = (min_dim/2) / sin(fov/2)；fov≥180° 时 sin=1，
        圆盘半径恰好是 min_dim/2。
        """
        if min_dim_px <= 0:
            return 1.0
        fov = min(max(float(fov_deg), 1e-6), 179.999)
        half = min(90.0, fov / 2.0)
        return (min_dim_px * 0.5) / max(1e-9, math.sin(deg2rad(half)))


class AzimuthalEquidistantProjection(_BaseProjection):
    """等距方位投影 (Azimuthal Equidistant, 俗称鱼眼)。

      forward:  h = sqrt(v[0]²+v[1]²);  f = atan2(h, -v[2]) / h
                x = v[0]*f, y = v[1]*f
      backward: a = sqrt(x²+y²);  f = sin(a)/a;  v[2] = -cos(a)

    保持投影中心到任意点的真实角距离 (屏幕半径 = 角距离),
    是极坐标天空图/全天空相机最常用的投影。max FOV 360°。
    """

    name = "azimuthal_equidistant"
    max_fov_deg = 360.0

    def _forward(self, v: np.ndarray) -> tuple[float, float]:
        rq1 = v[0] * v[0] + v[1] * v[1]
        if rq1 > 1e-30:
            h = math.sqrt(rq1)
            # atan2(h, -v[2]) = 与天顶(-z)的角距离 c
            f = math.atan2(h, -v[2]) / h
            return v[0] * f, v[1] * f
        # 中心: v[2] < 0 = 天顶
        if v[2] < 0:
            return 0.0, 0.0
        return float("inf"), float("inf")

    def _backward(self, x: float, y: float) -> np.ndarray:
        a = math.sqrt(x * x + y * y)
        if a > math.pi:
            # 超过 180°, 不可见
            a = math.pi
        f = (math.sin(a) / a) if a > 1e-15 else 1.0
        return np.array([x * f, y * f, -math.cos(a)])

    def domain_sdf(self, x_n: float, y_n: float) -> float:
        """等距方位有效域 = 半径 π 的圆盘（半张天球以外没有定义）。"""
        return math.hypot(x_n, y_n) - math.pi

    def is_valid_vec(self, v: np.ndarray) -> bool:
        v = np.asarray(v, dtype=float)
        rq1 = float(v[0] * v[0] + v[1] * v[1])
        return rq1 > 1e-30 or float(v[2]) < 0.0

    def validity_mask(self, vv) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        rq1 = arr[:, 0] * arr[:, 0] + arr[:, 1] * arr[:, 1]
        return (rq1 > 1e-30) | (arr[:, 2] < 0.0)

    def project_vec_many(self, vv) -> tuple[np.ndarray, np.ndarray]:
        """批量等距方位投影（解析式，与 `_forward` 同源）。

        星象仪的星点/网格每帧上千点都走这条（QGIS 对照见
        ``docs/learn/2026-11-17-qgis-local-study.md`` §2.4：PROJ 的
        ``proj_trans_generic`` 一次变换整条数组，我们原来在基类里逐点循环）。
        中心 x=y=0 按 v[2] 分流，与 `_forward` 完全一致：
          - 天顶 (v[2]<0) → (0,0)；
          - 对跖点 (v[2]>0) → inf，绘制端按「不可见」丢弃。
        """
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        rq1 = arr[:, 0] * arr[:, 0] + arr[:, 1] * arr[:, 1]
        h = np.sqrt(rq1)
        ok = rq1 > 1e-30
        xs = np.full(len(arr), np.inf, dtype=float)
        ys = np.full(len(arr), np.inf, dtype=float)
        c = np.arctan2(h[ok], -arr[ok, 2]) / h[ok]
        xs[ok] = arr[ok, 0] * c
        ys[ok] = arr[ok, 1] * c
        center_zenith = (~ok) & (arr[:, 2] < 0.0)
        xs[center_zenith] = 0.0
        ys[center_zenith] = 0.0
        return xs, ys


class PerspectiveProjection(_BaseProjection):
    """透视投影 (Pinhole camera)。

      视空间: 相机沿 -z 看, 可见点 v[2] < 0 (在相机前方)。
      归一化坐标:
          x_n = v[0] / (-v[2])     # screen-up 轴 (北分量)
          y_n = v[1] / (-v[2])     # screen-right 轴 (东分量)
      这是针孔相机的透视除法; 远处天球点方向 = 射线方向。
      反投影: d = sqrt(1+x²+y²); v = (x/d, y/d, -1/d)。

    与等距方位投影不同: 透视是"看向一个窗口", 视场中心物体无畸变地放大,
    视场外物体被裁剪 (背向相机 v[2]>=0 返回 inf)，符合人眼观感 (非全天圆顶)。
    """

    name = "perspective"
    max_fov_deg = 179.999

    def _forward(self, v: np.ndarray) -> tuple[float, float]:
        # 透视除法; v[2]>=0 = 相机背面, 不可见
        if -v[2] <= 1e-12:
            return float("inf"), float("inf")
        inv = 1.0 / (-v[2])
        return v[0] * inv, v[1] * inv

    def _backward(self, x: float, y: float) -> np.ndarray:
        d = math.sqrt(1.0 + x * x + y * y)
        return np.array([x / d, y / d, -1.0 / d])

    def is_valid_vec(self, v: np.ndarray) -> bool:
        v = np.asarray(v, dtype=float)
        return -float(v[2]) > 1e-12

    def validity_mask(self, vv) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        return -arr[:, 2] > 1e-12

    def screen_scale(self, min_dim_px: float, fov_deg: float) -> float:
        """半视场角 -> min_dim/2 像素。

        边缘 off-axis 角 = fov/2, 归一化坐标 = tan(fov/2)。
        故 scale = (min_dim/2) / tan(fov/2)。
        """
        if min_dim_px <= 0:
            return 1.0
        return (min_dim_px * 0.5) / math.tan(deg2rad(fov_deg) * 0.5)

    def project_vec_many(self, vv) -> tuple[np.ndarray, np.ndarray]:
        """批量透视投影（解析式，与 _forward 同源）。"""
        arr = np.atleast_2d(np.asarray(vv, dtype=float))
        denom = -arr[:, 2]
        ok = denom > 1e-12
        xs = np.full(len(arr), np.nan, dtype=float)
        ys = np.full(len(arr), np.nan, dtype=float)
        inv = 1.0 / denom[ok]
        xs[ok] = arr[ok, 0] * inv
        ys[ok] = arr[ok, 1] * inv
        return xs, ys


# ---------------------------------------------------------------------------
# 工厂函数
# ---------------------------------------------------------------------------
def make_projection(name: str) -> _BaseProjection:
    """按名称创建投影实例。"""
    name = name.lower().replace("_", "")
    table = {
        "stereographic": StereographicProjection,
        "orthographic": OrthographicProjection,
        # 标准名 azimuthal_equidistant（类名同源）；旧表键少了 "al"，
        # 用标准名反而找不到 —— 两个都留，老调用不受影响。
        "azimuthalequidistant": AzimuthalEquidistantProjection,
        "azimuthequidistant": AzimuthalEquidistantProjection,
        "fisheye": AzimuthalEquidistantProjection,
        "perspective": PerspectiveProjection,
        "pinhole": PerspectiveProjection,
    }
    if name not in table:
        raise ValueError(f"未知投影: {name!r}; 可选: {list(table.keys())}")
    return table[name]()


#: 投影的中文名与"适合看什么"。给 UI 用，避免界面自己另写一份说法。
#: ``fov_max`` 只是该投影的**渲染建议上限**，视图侧还会按 ViewState 再夹一次。
PROJECTION_INFO = {
    "perspective": {
        "zh": "透视",
        "hint": "窄视场看月面 / 行星，中心无畸变",
        "fov_max": 120.0,
    },
    "stereographic": {
        "zh": "球极",
        "hint": "认星座：形状保角，大圆成弧",
        "fov_max": 160.0,
    },
    "orthographic": {
        "zh": "正射",
        "hint": "像看天球仪：一次只半个天球",
        "fov_max": 179.999,
    },
    "azimuthal_equidistant": {
        "zh": "等距方位",
        "hint": "鱼眼：量角距最准，边缘拉伸大",
        "fov_max": 360.0,
    },
}


def projection_names() -> tuple[str, ...]:
    """UI 下拉用的稳定顺序（先常用后特殊）。"""
    return ("perspective", "stereographic", "orthographic",
            "azimuthal_equidistant")


# ---------------------------------------------------------------------------
# 自检: 往返测试 (az,alt -> project -> unproject -> az,alt)
# ---------------------------------------------------------------------------
def _self_test() -> None:
    """运行往返测试: 误差 < 0.01°。"""
    projections = [
        StereographicProjection(),
        OrthographicProjection(),
        AzimuthalEquidistantProjection(),
    ]
    # 测试点 (az_deg, alt_deg) — 避开天顶 (az 奇异) 和地平线边缘
    test_points = [
        (0.0, 45.0), (90.0, 30.0), (180.0, 60.0), (270.0, 10.0),
        (45.0, 80.0), (135.0, 20.0), (225.0, 50.0), (315.0, 70.0),
        (10.0, 0.0), (200.0, 45.0),
    ]
    max_err = 0.0
    for proj in projections:
        for az0, alt0 in test_points:
            x, y = proj.project_azalt(az0, alt0)
            az1, alt1 = proj.unproject_azalt(x, y)
            # 计算角距离误差 (度)
            # 简化: 直接比较 az/alt 差 (处理 az 环绕)
            daz = abs(az1 - az0) % 360.0
            if daz > 180.0:
                daz = 360.0 - daz
            dalt = abs(alt1 - alt0)
            err = math.sqrt(daz ** 2 + dalt ** 2)
            if err > max_err:
                max_err = err
            assert err < 0.01, (
                f"往返测试失败 [{proj.name}]: az={az0}, alt={alt0} "
                f"-> ({x:.4f},{y:.4f}) -> az={az1:.4f}, alt={alt1:.4f}, "
                f"误差={err:.6f}°"
            )
    # 测试 GroundStation + 坐标链
    station = GroundStation(20.0, 10.0, 200.0, "ExampleSite")
    jd = 2460000.5  # 任意测试日期
    v = vec_from_radec(100.0, 30.0)
    v_altaz = j2000_to_altaz(v, station, jd)
    v_back = altaz_to_j2000(v_altaz, station, jd)
    dot = float(np.dot(normalize(v), normalize(v_back)))
    assert abs(dot - 1.0) < 1e-6, f"坐标链往返失败: dot={dot}"

    if max_err > 0:
        print(f"[celestial_geometry] 自检通过, 最大往返误差 = {max_err:.6f}° (<0.01°)")


if __name__ == "__main__":
    _self_test()

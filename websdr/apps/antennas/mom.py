"""Thin-wire method of moments (numpy only) for antennas made of straight segments.

Mixed-potential electric field integral equation, triangular current basis over pairs of segments (so charge is constant on each
segment), Galerkin testing, reduced thin-wire kernel R = sqrt(d^2 + a^2).  The 1/R part of the kernel is integrated in closed form
along the source segment and by Gauss quadrature along the test segment; the smooth rest (exp(-jkR) - 1)/R by 2-point Gauss.  Junctions
of k wires get k - 1 basis functions (Kirchhoff's law holds by construction).  An optional perfect ground at z = 0 is included by
images; wire ends that touch it are connected to it.  Time convention exp(+jwt), peak values, SI units.  Theory: R. F. Harrington,
"Field Computation by Moment Methods" (1968); C. A. Balanis, "Antenna Theory", chapter 8.

Valid for wires that are thin against the wavelength and the segment length (segment > ~2 radii), well separated (> ~4 radii).  The
feed is a delta gap: fine for the impedance of thin wires, the susceptance of thick ones depends a little on the segmentation.
"""
from __future__ import annotations

import numpy as np

C0 = 299792458.0
MU0 = 4e-7 * np.pi
EPS0 = 1.0 / (MU0 * C0 * C0)
ETA0 = MU0 * C0
MAX_SEGMENTS = 260
_G2 = np.array([0.5 - 0.5 / 3 ** 0.5, 0.5 + 0.5 / 3 ** 0.5])
_G6, _W6 = np.polynomial.legendre.leggauss(6)
_G6, _W6 = (_G6 + 1) / 2, _W6 / 2


class MomError(ValueError):
    pass


class Wires:
    """Segmented geometry.  ``wires``: [(points (n, 3), radius)] in metres; ``ports``: [(wire, vertex)], each a gap at the start of the
    span that leaves that vertex (or at the end of the last span)."""

    def __init__(self, wires, ports, seg_len: float, ground: bool = False, sigma: float | None = None, min_seg: int = 1) -> None:
        a, b, rad, first = [], [], [], {}
        for w, (pts, r) in enumerate(wires):
            pts = np.asarray(pts, float)
            for v in range(len(pts) - 1):
                length = float(np.linalg.norm(pts[v + 1] - pts[v]))
                if length <= 0:
                    raise MomError("zero-length wire")
                n = max(min_seg if len(pts) == 2 else 1, int(np.ceil(length / seg_len - 1e-9)))
                n = max(1, min(n, int(length / (2.0 * r))))                # thin-wire limit: segments longer than the diameter
                t = np.linspace(0, 1, n + 1)[:, None]
                p = pts[v] * (1 - t) + pts[v + 1] * t
                first[w, v] = (len(a), 0)
                a.extend(p[:-1])
                b.extend(p[1:])
                rad.extend([r] * n)
                first[w, v + 1] = (len(a) - 1, 1)                       # overwritten when another span leaves the vertex
        if len(a) > MAX_SEGMENTS:
            raise MomError(f"too many segments ({len(a)})")
        self.a, self.b, self.rad = np.array(a), np.array(b), np.array(rad)
        d = self.b - self.a
        self.h = np.linalg.norm(d, axis=1)
        self.u = d / self.h[:, None]
        self.ground, self.sigma = ground, sigma
        self.S = S = len(self.h)
        self._basis(ground)
        self.V = np.array([self.C[:, 2 * s + e] for s, e in (first[p] for p in ports)]).T    # (N, ports)
        self.ports = len(ports)
        self._parts = [self._geometry(self.a, self.u, self.u @ self.u.T, 1.0)]
        if ground:
            m = np.array([1.0, 1.0, -1.0])
            ui = self.u * m                                                # mirrored direction; the image current is -(mirrored)
            self._parts.append(self._geometry(self.a * m, ui, -(self.u @ ui.T), -1.0))
        self._overlap = None
        self.M = np.zeros((2 * S, 2 * S))                                  # overlap of the shape functions, for the wire loss
        i = np.arange(S)
        self.M[2 * i, 2 * i] = self.M[2 * i + 1, 2 * i + 1] = self.h / 3
        self.M[2 * i, 2 * i + 1] = self.M[2 * i + 1, 2 * i] = self.h / 6

    def _basis(self, ground: bool) -> None:
        S, tol = self.S, 1e-4 * self.h.min()
        ends = np.empty((2 * S, 3))
        ends[0::2], ends[1::2] = self.a, self.b
        node = -np.ones(2 * S, int)
        groups = []
        for e in range(2 * S):
            if node[e] < 0:
                same = np.flatnonzero((node < 0) & (np.linalg.norm(ends - ends[e], axis=1) < tol))
                node[same] = len(groups)
                groups.append(same)
        out = np.where(np.arange(2 * S) % 2 == 0, 1.0, -1.0)                 # sign of a current that leaves the node through that end
        rows = []
        for g in groups:
            if ground and abs(ends[g[0], 2]) < tol:
                for e in g:
                    rows.append({e: out[e]})
            else:
                for e in g[1:]:
                    rows.append({g[0]: -out[g[0]], e: out[e]})
        self.C = np.zeros((len(rows), 2 * S))                              # basis function -> value at segment (start, end)
        self._ends = np.zeros((2, len(rows)), int)                          # the same, as (index, value) of its one or two ends
        self._vals = np.zeros((2, len(rows)))
        for m, r in enumerate(rows):
            for i, (e, v) in enumerate(r.items()):
                self.C[m, e] = self._vals[i, m] = v
                self._ends[i, m] = e

    def _geometry(self, src, us, dot, sign):
        """Everything that does not depend on the frequency for one set of sources (the wires or their image)."""
        S, h = self.S, self.h
        a2 = (self.rad[:, None] ** 2 + self.rad[None, :] ** 2) / 2          # (test, source)
        obs = self.a[:, None] + self.u[:, None] * (h[:, None] * _G6)[..., None]          # (S, 6, 3)
        v = obs[:, :, None] - src                                         # (S, 6, S, 3)
        x = np.einsum("tqsk,sk->tqs", v, us)
        rho2 = np.maximum(np.einsum("tqsk,tqsk->tqs", v, v) - x * x, 0) + a2[:, None]
        rho = np.sqrt(rho2)
        i0 = np.arcsinh((h - x) / rho) + np.arcsinh(x / rho)
        i1 = (np.sqrt((h - x) ** 2 + rho2) - np.sqrt(x * x + rho2) + x * i0) / h
        inner = np.stack([i0 - i1, i1], -1)                               # source shape: falling, rising
        shape = np.stack([1 - _G6, _G6], -1) * _W6[:, None]                # test shape
        stat = np.einsum("t,qa,tqsb->tasb", h, shape, inner)
        o2 = self.a[:, None] + self.u[:, None] * (h[:, None] * _G2)[..., None]
        s2 = src[:, None] + us[:, None] * (h[:, None] * _G2)[..., None]
        dist = np.linalg.norm(o2[:, :, None, None] - s2, axis=-1)            # (S, 2, S, 2)
        R = np.sqrt(dist ** 2 + a2[:, None, :, None])
        w = np.outer(h, h)[:, None, :, None] / 4
        return stat, R, w / R, dot, sign

    def matrix(self, f: float):
        k, w = 2 * np.pi * f / C0, 2 * np.pi * f
        S = self.S
        A = np.zeros((2 * S, 2 * S), complex)
        G = np.zeros((S, S), complex)
        for stat, R, wr, dot, sign in self._parts:
            g = (np.exp(-1j * k * R) - 1) * wr
            p0, p1 = g[:, 0] * _G2[1] + g[:, 1] * _G2[0], g[:, 0] * _G2[0] + g[:, 1] * _G2[1]          # shapes (falling, rising) of the test side
            t = np.stack([p0, p1], 1)
            t = np.stack([t[..., 0] * _G2[1] + t[..., 1] * _G2[0], t[..., 0] * _G2[0] + t[..., 1] * _G2[1]], -1) + stat
            A += (t * dot[:, None, :, None]).reshape(2 * S, 2 * S)
            G += sign * t.sum((1, 3))
        ca, cg = 1j * w * MU0 / (4 * np.pi), 1 / (4j * np.pi * w * EPS0)
        Z = 0
        for i in range(2):                                                # C A C' + D G D', D = derivative of the basis
            for j in range(2):
                ei, ej, v = self._ends[i], self._ends[j], self._vals[i][:, None] * self._vals[j]
                di, dj = (2 * (ei % 2) - 1) / self.h[ei // 2], (2 * (ej % 2) - 1) / self.h[ej // 2]
                Z = Z + v * (ca * A[ei[:, None], ej] + cg * di[:, None] * dj * G[(ei // 2)[:, None], ej // 2])
        Z = (Z + Z.T) / 2
        if self.sigma:
            self._loss = np.sqrt(w * MU0 / (2 * self.sigma)) / (2 * np.pi * self.rad)         # skin effect, ohm/m
            if self._overlap is None:                                      # (all radii may differ, the frequency factor is common)
                self._overlap = self.C @ (self.M / np.repeat(self.rad, 2)) @ self.C.T
            Z = Z + np.sqrt(w * MU0 / (2 * self.sigma)) / (2 * np.pi) * (1 + 1j) * self._overlap
        return Z

    def solve(self, f: float):
        """(Y, I): port admittance matrix and the basis currents for 1 V at each port in turn (columns)."""
        cur = np.linalg.solve(self.matrix(f), self.V.astype(complex))
        return self.V.T @ cur, cur

    def loss_power(self, cur) -> float:
        """Power lost in the wires for a current vector (after ``matrix`` ran at that frequency)."""
        if not self.sigma:
            return 0.0
        c = self.C.T @ cur
        return 0.5 * float(np.real(np.conj(c) @ (self.M * np.repeat(self._loss, 2)) @ c))

    def far(self, cur, f: float, theta, phi):
        """(E_theta, E_phi) scaled so that |E|^2 is the radiated power per unit solid angle (W/sr); arrays of the shape of theta."""
        k = 2 * np.pi * f / C0
        th, ph = np.broadcast_arrays(np.asarray(theta, float), np.asarray(phi, float))
        st, ct, sp, cp = np.sin(th).ravel(), np.cos(th).ravel(), np.sin(ph).ravel(), np.cos(ph).ravel()
        rh = np.stack([st * cp, st * sp, ct], -1)
        c = self.C.T @ cur
        N = np.zeros((len(rh), 3), complex)
        p = (self.a[:, None] + self.u[:, None] * (self.h[:, None] * _G2)[..., None]).reshape(-1, 3)
        i = (c[0::2, None] * (1 - _G2) + c[1::2, None] * _G2) * self.h[:, None] / 2
        m = (i[..., None] * self.u[:, None]).reshape(-1, 3)
        N += np.exp(1j * k * (rh @ p.T)) @ m
        if self.ground:
            mir = np.array([1.0, 1.0, -1.0])
            N += np.exp(1j * k * (rh @ (p * mir).T)) @ (-m * mir)
        s = -1j * k * np.sqrt(ETA0 / 2) / (4 * np.pi)
        et = N[:, 0] * ct * cp + N[:, 1] * ct * sp - N[:, 2] * st
        ep = -N[:, 0] * sp + N[:, 1] * cp
        if self.ground:
            et, ep = np.where(ct < -1e-9, 0, et), np.where(ct < -1e-9, 0, ep)
        return (s * et).reshape(th.shape), (s * ep).reshape(th.shape)

    def radiated(self, cur, f: float) -> float:
        """Total radiated power: Gauss-Legendre in cos(theta), uniform in phi."""
        span = np.linalg.norm(np.ptp(np.concatenate([self.a, self.b]), axis=0)) * 2 * np.pi * f / C0
        if self.ground:
            span += 2 * float(max(self.a[:, 2].max(), self.b[:, 2].max())) * 2 * np.pi * f / C0
        n = int(min(48, max(12, span * 0.75 + 10)))
        x, w = np.polynomial.legendre.leggauss(n)
        if self.ground:
            x, w = (x + 1) / 2, w / 2
        m = int(min(96, max(16, 1.3 * n)))
        ph = np.arange(m) * 2 * np.pi / m
        et, ep = self.far(cur, f, np.arccos(x)[:, None], ph[None])
        return float((w[:, None] * (abs(et) ** 2 + abs(ep) ** 2)).sum() * 2 * np.pi / m)

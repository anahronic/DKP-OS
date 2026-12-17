# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.detmath — deterministic arithmetic and interval math.

Determinism invariants (DKP-COURT ARCHITECTURE, deterministic kernel layer):
  * No floats leave the kernel without being paired with their canonical
    decimal representation used for hashing.
  * All division is exact-decimal (``Decimal``) — binary floats never enter
    protocol computations.
  * Interval arithmetic is closed under the operations used by IMPACT/justice
    (add, sub, mul, div, min, max, abs, midpoint, width).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, getcontext, ROUND_HALF_EVEN, localcontext

getcontext().prec = 50
ZERO = Decimal(0)
ONE = Decimal(1)


def D(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


@dataclass(frozen=True)
class Interval:
    """Bounded interval [lo, hi] with deterministic operations."""
    lo: Decimal
    hi: Decimal

    def __post_init__(self):
        if self.lo > self.hi:
            raise ValueError(f"empty interval [{self.lo}, {self.hi}]")

    @staticmethod
    def point(x) -> "Interval":
        d = D(x)
        return Interval(d, d)

    @staticmethod
    def symmetric(width) -> "Interval":
        w = abs(D(width))
        return Interval(-w, w)

    def __add__(self, o: "Interval") -> "Interval":
        return Interval(self.lo + o.lo, self.hi + o.hi)

    def __sub__(self, o: "Interval") -> "Interval":
        return Interval(self.lo - o.hi, self.hi - o.lo)

    def __mul__(self, o: "Interval") -> "Interval":
        cands = [self.lo * o.lo, self.lo * o.hi, self.hi * o.lo, self.hi * o.hi]
        return Interval(min(cands), max(cands))

    def __truediv__(self, o: "Interval") -> "Interval":
        if o.lo <= ZERO <= o.hi:
            raise ZeroDivisionError("interval contains zero")
        return self * Interval(ONE / o.hi, ONE / o.lo)

    def scale(self, k) -> "Interval":
        kd = D(k)
        return Interval(min(self.lo * kd, self.hi * kd), max(self.lo * kd, self.hi * kd))

    def abs(self) -> "Interval":
        return Interval(min(abs(self.lo), abs(self.hi)), max(abs(self.lo), abs(self.hi)))

    def contains_zero(self) -> bool:
        return self.lo <= ZERO <= self.hi

    def width(self) -> Decimal:
        return self.hi - self.lo

    def midpoint(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 50
            return (self.lo + self.hi) / 2

    def intersects(self, o: "Interval") -> bool:
        return max(self.lo, o.lo) <= min(self.hi, o.hi)

    def __repr__(self) -> str:
        return f"[{self.lo}, {self.hi}]"


def exact_div(a, b) -> Decimal:
    if D(b) == ZERO:
        raise ZeroDivisionError("division by zero in deterministic core")
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.rounding = ROUND_HALF_EVEN
        return D(a) / D(b)


def round_half_even(x, places: int = 6) -> Decimal:
    q = Decimal(1).scaleb(-places)
    with localcontext() as ctx:
        ctx.rounding = ROUND_HALF_EVEN
        return D(x).quantize(q)

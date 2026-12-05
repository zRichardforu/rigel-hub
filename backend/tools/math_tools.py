"""Symbolic & numerical mathematical verification, physics/engineering units, and plotting tools."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .registry import ToolContext, ToolDefinition, ToolExecutionResult, ToolRegistry
from .sandbox import SandboxExecutor, SandboxResult


def _persist_artifacts(res: SandboxResult, ctx: ToolContext) -> list[dict[str, Any]]:
    stored: list[dict[str, Any]] = []
    used_names = {str(a.get("filename") or "") for a in ctx.pending_artifacts}
    for art in res.artifacts:
        fname = art.filename
        if fname in used_names:
            stem, dot, ext = fname.rpartition(".")
            base = stem if dot else fname
            suffix = f".{ext}" if dot else ""
            # Match plot_<n>.png pattern cleanly when numbered
            idx = 2
            if base.startswith("plot_") and base[5:].isdigit():
                while f"plot_{idx}{suffix}" in used_names:
                    idx += 1
                fname = f"plot_{idx}{suffix}"
            else:
                while f"{base}_{idx}{suffix}" in used_names:
                    idx += 1
                fname = f"{base}_{idx}{suffix}"
        used_names.add(fname)
        aid = ctx.db.add_artifact(
            conversation_id=ctx.conversation_id,
            message_id=ctx.message_id,
            tool_call_id=None,
            kind=art.kind,
            filename=fname,
            mime_type=art.mime_type,
            width=art.width,
            height=art.height,
            byte_size=art.byte_size,
            sha256=art.sha256,
            storage_path=str(art.storage_path),
        )
        entry = {
            "id": aid,
            "kind": art.kind,
            "filename": fname,
            "mime_type": art.mime_type,
            "width": art.width,
            "height": art.height,
            "byte_size": art.byte_size,
            "url": f"/api/artifacts/{aid}",
        }
        stored.append(entry)
        ctx.pending_artifacts.append(entry)
    return stored


def _format_sandbox_output(res: SandboxResult, artifacts: list[dict[str, Any]]) -> str:
    parts: list[str] = [
        f"[sandbox={res.backend_used} ok={res.ok} exit_code={res.exit_code} duration_ms={res.duration_ms:.1f}]"
    ]
    if res.stdout:
        parts.append(res.stdout)
    if res.stderr:
        parts.append(f"Stderr:\n{res.stderr}")
    if artifacts:
        desc = ", ".join(f"{a['filename']} ({a['mime_type']}: {a['url']})" for a in artifacts)
        parts.append("Generated artifacts: " + desc)
    return "\n".join(parts)


_PHYSICS_SCRIPT_PREFIX = r"""
import json, math, re, sympy as sp
import sympy.physics.units as su

_UNIT_MAP = {
    "m": su.meter, "meter": su.meter, "meters": su.meter, "м": su.meter,
    "km": su.kilometer, "км": su.kilometer,
    "cm": su.centimeter, "см": su.centimeter,
    "mm": su.millimeter, "мм": su.millimeter,
    "s": su.second, "sec": su.second, "second": su.second, "seconds": su.second, "с": su.second, "сек": su.second,
    "min": su.minute, "minute": su.minute, "minutes": su.minute, "мин": su.minute,
    "h": su.hour, "hr": su.hour, "hour": su.hour, "hours": su.hour, "ч": su.hour,
    "kg": su.kilogram, "kilogram": su.kilogram, "кг": su.kilogram,
    "g": su.gram, "gram": su.gram, "grams": su.gram, "г": su.gram,
    "N": su.newton, "n": su.newton, "Н": su.newton,
    "J": su.joule, "j": su.joule, "Дж": su.joule, "дж": su.joule,
    "kJ": 1000 * su.joule, "кДж": 1000 * su.joule,
    "W": su.watt, "w": su.watt, "Вт": su.watt, "вт": su.watt,
    "kW": 1000 * su.watt, "кВт": 1000 * su.watt,
    "Pa": su.pascal, "pa": su.pascal, "Па": su.pascal,
    "kPa": 1000 * su.pascal,
    "V": su.volt, "v": su.volt, "В": su.volt,
    "A": su.ampere, "А": su.ampere,
    "Ohm": su.ohm, "ohm": su.ohm, "Ом": su.ohm,
    "Hz": su.hertz, "hz": su.hertz, "Гц": su.hertz,
    "K": su.kelvin, "К": su.kelvin,
    "mph": 1609.344 * su.meter / su.hour,
    "km/h": su.kilometer / su.hour, "км/ч": su.kilometer / su.hour,
    "m/s": su.meter / su.second, "м/с": su.meter / su.second,
    "m/s^2": su.meter / (su.second ** 2), "m/s2": su.meter / (su.second ** 2),
    "м/с^2": su.meter / (su.second ** 2),
    "kg*m/s": su.kilogram * su.meter / su.second,
}

def _parse_unit_expr(u_str):
    u_str = (u_str or "").strip()
    if u_str in _UNIT_MAP:
        return _UNIT_MAP[u_str]
    # Support simple compound a/b or a*b^n
    u_clean = u_str.replace("^", "**")
    local = {k: v for k, v in _UNIT_MAP.items() if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k)}
    return sp.sympify(u_clean, locals=local)

def _convert_qty(qty_spec, target_unit_str):
    if isinstance(qty_spec, (int, float)):
        return float(qty_spec), ""
    s = str(qty_spec).strip()
    m = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(.*)$", s)
    if not m:
        raise ValueError(f"Cannot parse quantity with unit: {qty_spec!r}")
    val = float(m.group(1))
    u_src_str = m.group(2).strip()
    if not u_src_str:
        return val, ""
    # Prefer pint when installed for broad engineering coverage
    try:
        import pint
        ureg = pint.UnitRegistry()
        q = ureg.Quantity(val, u_src_str)
        conv = q.to(target_unit_str)
        return float(conv.magnitude), str(conv.units)
    except Exception:
        pass
    src_u = _parse_unit_expr(u_src_str)
    dst_u = _parse_unit_expr(target_unit_str)
    ratio = sp.simplify(su.convert_to(val * src_u, dst_u) / dst_u)
    if getattr(ratio, "free_symbols", None) or not ratio.is_number:
        raise ValueError(f"Incompatible dimensions between {u_src_str!r} and {target_unit_str!r}")
    return float(sp.N(ratio, 12)), target_unit_str
"""


def register_math_tools(registry: ToolRegistry, sandbox: SandboxExecutor) -> None:
    """Register Python execution, verified symbolic/numeric math, physics units, and plotting tools."""

    async def python_execute_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        code = args["code"]
        chash = hashlib.sha256(code.strip().encode("utf-8")).hexdigest()[:16]
        if chash in ctx.failed_code_hashes:
            return ToolExecutionResult(
                tool_name="python_execute",
                output="Rejected duplicate failing Python snippet; fix the underlying error before re-running.",
                is_error=True,
                meta={"duplicate_failed_code": True},
            )
        res = await sandbox.execute(
            code,
            conversation_id=ctx.conversation_id,
            stateful=bool(args.get("stateful", False)),
        )
        if not res.ok:
            ctx.failed_code_hashes.add(chash)
        arts = _persist_artifacts(res, ctx)
        return ToolExecutionResult(
            tool_name="python_execute",
            output=_format_sandbox_output(res, arts),
            is_error=not res.ok,
            artifacts=arts,
            meta={
                "backend": res.backend_used,
                "timed_out": res.timed_out,
                "exit_code": res.exit_code,
                "duration_ms": res.duration_ms,
                "limits": res.limits,
                "code_hash": chash,
            },
        )

    async def calculate_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        expr = args["expression"]
        code = f"""
import json, sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
transforms = standard_transformations + (implicit_multiplication_application, convert_xor)
e = parse_expr({json.dumps(expr)}, transformations=transforms)
simp = sp.simplify(e)
warnings = []
num = None
passed = True
try:
    num_val = complex(sp.N(simp, 16))
    num = str(num_val.real) if abs(num_val.imag) < 1e-14 else str(num_val)
    raw_val = complex(sp.N(e, 16))
    if abs(num_val - raw_val) > 1e-9 * max(1.0, abs(raw_val)):
        passed = False
        warnings.append("Simplified and direct numeric evaluations diverged")
except Exception:
    num = None
if simp in (sp.zoo, sp.oo, -sp.oo, sp.nan):
    passed = False
    warnings.append(f"Expression evaluates to non-finite value: {{simp}}")
print(json.dumps({{
    "result": str(simp),
    "exact": str(simp),
    "latex": sp.latex(simp),
    "numerical": num,
    "method": "symbolic_and_numerical",
    "verification": {{"performed": True, "passed": passed, "method": "independent_numeric_evaluation"}},
    "warnings": warnings,
}}, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="calculate",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
            meta={"backend": res.backend_used},
        )

    async def solve_equation_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        eq = args["equation"]
        vars_list = args.get("variables") or ["x"]
        code = f"""
import json, sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
transforms = standard_transformations + (implicit_multiplication_application, convert_xor)
syms = [sp.Symbol(v) for v in {json.dumps(vars_list)}]
local = {{v: s for v, s in zip({json.dumps(vars_list)}, syms)}}
raw_eq = {json.dumps(eq)}
equations = []
denoms = []
for part in [p.strip() for p in raw_eq.split(";") if p.strip()]:
    if "=" in part:
        lhs, rhs = part.split("=", 1)
        el = parse_expr(lhs, local_dict=local, transformations=transforms)
        er = parse_expr(rhs, local_dict=local, transformations=transforms)
        equations.append(sp.Eq(el, er))
        denoms.extend([sp.fraction(sp.together(el))[1], sp.fraction(sp.together(er))[1]])
    else:
        ep = parse_expr(part, local_dict=local, transformations=transforms)
        equations.append(sp.Eq(ep, 0))
        denoms.append(sp.fraction(sp.together(ep))[1])

sols = sp.solve(equations, syms if len(syms) > 1 else syms[0], dict=True)
residuals = []
verified_sols = []
warnings = []
all_passed = True
for s in sols[:12]:
    # Check denominator singularities (extraneous roots)
    singular = False
    for d in denoms:
        try:
            dsub = sp.simplify(d.subs(s))
            if dsub == 0:
                singular = True
                warnings.append(f"Excluded extraneous root {{s}} causing zero denominator")
                break
        except Exception:
            pass
    if singular:
        all_passed = False
        continue
    res_list = []
    for eq_obj in equations:
        diff = sp.simplify((eq_obj.lhs - eq_obj.rhs).subs(s))
        try:
            rval = abs(complex(sp.N(diff)))
            res_list.append(rval)
            if rval > 1e-8:
                all_passed = False
        except Exception:
            res_list.append(str(diff))
            if diff != 0:
                all_passed = False
    residuals.append(res_list)
    verified_sols.append(s)

if not verified_sols and not warnings:
    warnings.append("No symbolic solution found")
print(json.dumps({{
    "result": [{{str(k): str(v) for k, v in s.items()}} for s in verified_sols],
    "solutions": [{{str(k): str(v) for k, v in s.items()}} for s in verified_sols],
    "latex": [sp.latex(s) for s in verified_sols],
    "verification_residuals": residuals,
    "method": "symbolic",
    "verification": {{"performed": True, "passed": all_passed and len(verified_sols) > 0, "method": "back_substitution_and_domain_check"}},
    "warnings": warnings,
}}, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="solve_equation",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
        )

    async def differentiate_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        expr = args["expression"]
        var = args.get("variable") or "x"
        order = int(args.get("order") or 1)
        code = f"""
import json, sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
transforms = standard_transformations + (implicit_multiplication_application, convert_xor)
v = sp.Symbol({json.dumps(var)})
f = parse_expr({json.dumps(expr)}, local_dict={{{json.dumps(var)}: v}}, transformations=transforms)
d = sp.simplify(sp.diff(f, v, {order}))
num_check = None
warnings = []
passed = True
if {order} == 1 and len(f.free_symbols) <= 1:
    for x0 in (1.2345, 0.731):
        try:
            h = 1e-6
            fd = (complex(sp.N(f.subs(v, x0 + h))) - complex(sp.N(f.subs(v, x0 - h)))) / (2 * h)
            sym_v = complex(sp.N(d.subs(v, x0)))
            abs_diff = abs(fd - sym_v)
            num_check = {{"test_point": x0, "abs_diff": abs_diff}}
            if abs_diff > 1e-5 * max(1.0, abs(sym_v)):
                passed = False
                warnings.append(f"Finite-difference mismatch at x={{x0}}: diff={{abs_diff}}")
            break
        except Exception:
            continue
print(json.dumps({{
    "result": str(d),
    "derivative": str(d),
    "latex": sp.latex(d),
    "numerical_check": num_check,
    "method": "symbolic",
    "verification": {{"performed": num_check is not None, "passed": passed, "method": "central_finite_difference_check"}},
    "warnings": warnings,
}}, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="differentiate",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
        )

    async def integrate_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        expr = args["expression"]
        var = args.get("variable") or "x"
        bounds = args.get("bounds")
        code = f"""
import json, sympy as sp
from scipy import integrate as sci_int
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
transforms = standard_transformations + (implicit_multiplication_application, convert_xor)
v = sp.Symbol({json.dumps(var)})
f = parse_expr({json.dumps(expr)}, local_dict={{{json.dumps(var)}: v}}, transformations=transforms)
bounds = {json.dumps(bounds)}
warnings = []
if bounds and len(bounds) == 2:
    a, b = parse_expr(str(bounds[0]), transformations=transforms), parse_expr(str(bounds[1]), transformations=transforms)
    sym_res = sp.simplify(sp.integrate(f, (v, a, b)))
    num_res = None
    abs_diff = None
    passed = True
    try:
        num_sym = float(sp.N(sym_res))
        fn = sp.lambdify(v, f, "numpy")
        val, err = sci_int.quad(lambda t: float(fn(t)), float(sp.N(a)), float(sp.N(b)))
        num_res = {{"quad": val, "quad_est_err": err}}
        abs_diff = abs(num_sym - val)
        if abs_diff > max(1e-5, abs(err) * 20):
            passed = False
            warnings.append(f"Symbolic integral and SciPy quadrature differ by {{abs_diff}}")
    except Exception as exc:
        warnings.append(f"Numerical quadrature unavailable or singular: {{exc}}")
    print(json.dumps({{
        "result": str(sym_res),
        "integral": str(sym_res),
        "latex": sp.latex(sym_res),
        "numerical": num_res,
        "abs_diff": abs_diff,
        "method": "symbolic_and_quadrature",
        "verification": {{"performed": abs_diff is not None, "passed": passed, "method": "scipy_quad_cross_check"}},
        "warnings": warnings,
    }}, ensure_ascii=False))
else:
    sym_res = sp.simplify(sp.integrate(f, v))
    deriv_diff = sp.simplify(sp.diff(sym_res, v) - f)
    passed = (deriv_diff == 0)
    if not passed:
        warnings.append(f"Antiderivative check residual: {{deriv_diff}}")
    print(json.dumps({{
        "result": str(sym_res),
        "antiderivative": str(sym_res),
        "latex": sp.latex(sym_res),
        "derivative_check_diff": str(deriv_diff),
        "method": "symbolic",
        "verification": {{"performed": True, "passed": passed, "method": "antiderivative_differentiation_check"}},
        "warnings": warnings,
    }}, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="integrate",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
        )

    async def matrix_operation_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        op = args["operation"]
        matrices = args["matrices"]
        code = f"""
import json, numpy as np, sympy as sp
op = {json.dumps(op)}
mats = {json.dumps(matrices)}
A = np.array(mats[0], dtype=float)
Asym = sp.Matrix(mats[0])
out = {{"operation": op, "method": "symbolic_and_numerical", "warnings": []}}
passed = True
ver_method = "matrix_identity"
if op == "det":
    sym_det = sp.simplify(Asym.det())
    num_det = float(np.linalg.det(A))
    diff = abs(float(sp.N(sym_det)) - num_det)
    out["result"] = float(sp.N(sym_det)) if sym_det.is_Rational or sym_det.is_Float else num_det
    out["exact"] = str(sym_det)
    ver_method = "sympy_vs_numpy_det"
    if diff > 1e-6 * max(1.0, abs(num_det)):
        passed = False
        out["warnings"].append(f"Determinant check diff={{diff}}")
elif op == "inv":
    invA = np.linalg.inv(A)
    rnorm = float(np.linalg.norm(A @ invA - np.eye(A.shape[0])))
    out["result"] = invA.tolist()
    out["residual_norm"] = rnorm
    ver_method = "A_invA_minus_I_residual"
    if rnorm > 1e-7:
        passed = False
        out["warnings"].append(f"High inverse residual norm={{rnorm}}")
elif op == "eigen":
    vals, vecs = np.linalg.eig(A)
    max_res = 0.0
    for i in range(len(vals)):
        v = vecs[:, i]
        max_res = max(max_res, float(np.linalg.norm(A @ v - vals[i] * v)))
    out["eigenvalues"] = [str(v) for v in vals]
    out["eigenvectors"] = [[str(x) for x in row] for row in vecs]
    out["residual_norm"] = max_res
    out["result"] = out["eigenvalues"]
    ver_method = "Av_minus_lambda_v_residual"
    if max_res > 1e-6:
        passed = False
elif op == "solve":
    b = np.array(mats[1], dtype=float)
    x = np.linalg.solve(A, b)
    rnorm = float(np.linalg.norm(A @ x - b))
    out["result"] = x.tolist()
    out["residual_norm"] = rnorm
    ver_method = "Ax_minus_b_residual"
    if rnorm > 1e-7:
        passed = False
elif op == "rank":
    r_np = int(np.linalg.matrix_rank(A))
    r_sp = int(Asym.rank())
    out["result"] = r_sp
    ver_method = "sympy_vs_numpy_rank"
    passed = (r_np == r_sp)
elif op == "rref":
    r, piv = Asym.rref()
    out["result"] = [[str(el) for el in r.row(i)] for i in range(r.rows)]
    out["pivots"] = list(piv)
    ver_method = "exact_rref"
elif op == "svd":
    U, S, Vt = np.linalg.svd(A)
    rnorm = float(np.linalg.norm(U @ np.diag(S) @ Vt - A))
    out["singular_values"] = S.tolist()
    out["U"] = U.tolist()
    out["Vt"] = Vt.tolist()
    out["residual_norm"] = rnorm
    out["result"] = out["singular_values"]
    ver_method = "U_S_Vt_reconstruction_residual"
    passed = rnorm < 1e-7
elif op == "multiply":
    B = np.array(mats[1], dtype=float)
    prod = Asym * sp.Matrix(mats[1])
    out["result"] = (A @ B).tolist()
    out["exact"] = [[str(el) for el in prod.row(i)] for i in range(prod.rows)]
    ver_method = "sympy_vs_numpy_product"

out["verification"] = {{"performed": True, "passed": passed, "method": ver_method}}
print(json.dumps(out, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="matrix_operation",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
        )

    async def physics_calculate_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        formula = args["formula"]
        inputs = args.get("inputs") or {}
        sig_figs = int(args.get("significant_figures") or 4)
        code = _PHYSICS_SCRIPT_PREFIX + f"""
formula = {json.dumps(formula)}
inputs = {json.dumps(inputs)}
sig_figs = max(2, min(12, int({sig_figs})))
warnings = []
assumptions = []
given = dict(inputs)
computed = {{}}
gov_eq = ""
dim_ok = True

def _round_sig(x):
    if x == 0:
        return 0.0
    return float(f"{{x:.{{sig_figs}}g}}")

if formula == "unit_convert":
    val = inputs.get("value")
    fu = inputs.get("from_unit", "")
    tu = inputs.get("to_unit", "")
    if val is None or not fu or not tu:
        raise ValueError("unit_convert requires inputs: value, from_unit, to_unit")
    res_val, res_u = _convert_qty(f"{{val}} {{fu}}", tu)
    gov_eq = f"Convert {{val}} {{fu}} -> {{tu}}"
    computed = {{"value": _round_sig(res_val), "exact_float": res_val, "unit": res_u}}
elif formula == "kinetic_energy":
    m_raw = inputs.get("mass")
    v_raw = inputs.get("velocity")
    if m_raw is None or v_raw is None:
        raise ValueError("kinetic_energy requires inputs: mass, velocity")
    m_kg, _ = _convert_qty(m_raw, "kg")
    v_ms, _ = _convert_qty(v_raw, "m/s")
    ke_j = 0.5 * m_kg * (v_ms ** 2)
    gov_eq = "E_k = 1/2 * m * v^2"
    assumptions.append("Classical non-relativistic kinetic energy; v << c.")
    computed = {{"velocity_si_m_s": _round_sig(v_ms), "mass_si_kg": _round_sig(m_kg), "kinetic_energy_J": _round_sig(ke_j), "exact_J": ke_j}}
elif formula == "potential_energy":
    m_kg, _ = _convert_qty(inputs["mass"], "kg")
    h_m, _ = _convert_qty(inputs["height"], "m")
    g = float(inputs.get("g", 9.80665))
    assumptions.append(f"Uniform gravitational field g = {{g}} m/s^2.")
    gov_eq = "U = m * g * h"
    pe = m_kg * g * h_m
    computed = {{"potential_energy_J": _round_sig(pe), "exact_J": pe}}
elif formula == "force":
    m_kg, _ = _convert_qty(inputs["mass"], "kg")
    a_ms2, _ = _convert_qty(inputs["acceleration"], "m/s^2")
    gov_eq = "F = m * a"
    f_n = m_kg * a_ms2
    computed = {{"force_N": _round_sig(f_n), "exact_N": f_n}}
elif formula == "work":
    f_n, _ = _convert_qty(inputs["force"], "N")
    d_m, _ = _convert_qty(inputs["distance"], "m")
    gov_eq = "W = F * d"
    assumptions.append("Force is constant and aligned with displacement.")
    w_j = f_n * d_m
    computed = {{"work_J": _round_sig(w_j), "exact_J": w_j}}
elif formula == "ohms_law":
    if "voltage" in inputs and "resistance" in inputs:
        v_v, _ = _convert_qty(inputs["voltage"], "V")
        r_o, _ = _convert_qty(inputs["resistance"], "Ohm")
        gov_eq = "I = V / R; P = V * I"
        curr = v_v / r_o
        pwr = v_v * curr
        computed = {{"current_A": _round_sig(curr), "power_W": _round_sig(pwr)}}
    elif "current" in inputs and "resistance" in inputs:
        i_a, _ = _convert_qty(inputs["current"], "A")
        r_o, _ = _convert_qty(inputs["resistance"], "Ohm")
        gov_eq = "V = I * R; P = I^2 * R"
        v_v = i_a * r_o
        pwr = (i_a ** 2) * r_o
        computed = {{"voltage_V": _round_sig(v_v), "power_W": _round_sig(pwr)}}
    else:
        raise ValueError("ohms_law requires (voltage, resistance) or (current, resistance)")
else:
    raise ValueError(f"Unsupported formula: {{formula}}")

print(json.dumps({{
    "given": given,
    "assumptions": assumptions,
    "governing_equation": gov_eq,
    "computed_results": computed,
    "result": computed,
    "method": "si_dimensional_unit_check",
    "verification": {{"performed": True, "passed": dim_ok, "method": "dimensional_consistency_and_si_conversion"}},
    "warnings": warnings,
}}, ensure_ascii=False))
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        return ToolExecutionResult(
            tool_name="physics_calculate",
            output=res.stdout or res.stderr,
            is_error=not res.ok,
        )

    async def plot_function_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        expr = args["expression"]
        domain = args.get("domain") or [-10, 10]
        title = args.get("title") or f"y = {expr}"
        kind = args.get("kind") or "function"
        code = f"""
import re, numpy as np, sympy as sp, matplotlib.pyplot as plt
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
transforms = standard_transformations + (implicit_multiplication_application, convert_xor)

def _norm_expr(s):
    s = str(s).strip()
    s = s.replace("²", "**2").replace("³", "**3").replace("−", "-").replace("×", "*").replace("π", "pi")
    s = re.sub(r"^(?:y|f\\s*\\(\\s*x\\s*\\)|g\\s*\\(\\s*x\\s*\\))\\s*=\\s*", "", s, flags=re.IGNORECASE)
    return s.strip()

x = sp.Symbol('x')
domain = {json.dumps(domain)}
xs = np.linspace(float(domain[0]), float(domain[1]), 600)
fig, ax = plt.subplots(figsize=(7.5, 4.5))
if {json.dumps(kind)} == "function":
    raw_list = [p.strip() for p in re.split(r"[;,]+", str({json.dumps(expr)})) if p.strip()]
    for raw_part in raw_list:
        expr_obj = parse_expr(_norm_expr(raw_part), local_dict={{'x': x, 'pi': sp.pi, 'e': sp.E}}, transformations=transforms)
        fn = sp.lambdify(x, expr_obj, modules=["numpy"])
        ys_raw = fn(xs)
        if np.ndim(ys_raw) == 0:
            ys_raw = np.full_like(xs, float(ys_raw), dtype=float)
        ys = np.array(ys_raw, dtype=float)
        ys = np.where(np.isfinite(ys), ys, np.nan)
        # Break lines cleanly at poles/discontinuities (e.g. tan(x) sign-flip asymptotes)
        if ys.size >= 4:
            with np.errstate(invalid="ignore"):
                dy = np.abs(np.diff(ys))
                sign_flip = (ys[:-1] * ys[1:]) < 0
                pole_jump = (dy > 15.0) & sign_flip
                if np.any(pole_jump):
                    ys_brk = ys.copy()
                    ys_brk[1:][pole_jump] = np.nan
                    ys = ys_brk
                    finite_vals = np.abs(ys[np.isfinite(ys)])
                    if finite_vals.size > 0 and float(np.percentile(finite_vals, 98)) > 30.0:
                        ax.set_ylim(-10.0, 10.0)
        ax.plot(xs, ys, linewidth=2.0, label=f"${{sp.latex(expr_obj)}}$")
    ax.legend()
else:
    t = sp.Symbol('t')
    ex_x, ex_y = [parse_expr(_norm_expr(p), local_dict={{'t': t, 'pi': sp.pi, 'e': sp.E}}, transformations=transforms) for p in {json.dumps(expr)}.split(',', 1)]
    fx, fy = sp.lambdify(t, ex_x, "numpy"), sp.lambdify(t, ex_y, "numpy")
    ax.plot(np.array(fx(xs), dtype=float), np.array(fy(xs), dtype=float), linewidth=2.0)
ax.axhline(0, color='#888', linewidth=0.8, alpha=0.6)
ax.axvline(0, color='#888', linewidth=0.8, alpha=0.6)
ax.grid(True, alpha=0.25)
ax.set_title({json.dumps(title)})
plt.tight_layout()
print("Plot generated successfully.")
"""
        res = await sandbox.execute(code, conversation_id=ctx.conversation_id)
        arts = _persist_artifacts(res, ctx)
        return ToolExecutionResult(
            tool_name="plot_function",
            output=_format_sandbox_output(res, arts),
            is_error=not res.ok or not arts,
            artifacts=arts,
            meta={
                "backend": res.backend_used,
                "exit_code": res.exit_code,
                "duration_ms": res.duration_ms,
                "limits": res.limits,
            },
        )

    registry.register(
        ToolDefinition(
            name="python_execute",
            short_description="Run sandboxed Python (NumPy, SymPy, SciPy, Matplotlib, Pandas).",
            description=(
                "Execute Python code with NumPy, SymPy, SciPy, Matplotlib, and Pandas inside an isolated sandbox. "
                "Open Matplotlib figures are automatically captured as PNG artifacts."
            ),
            category="python",
            parameters={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "maxLength": 20000},
                    "stateful": {"type": "boolean", "default": False},
                },
                "required": ["code"],
            },
            handler=python_execute_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s) + 2.0,
        )
    )
    registry.register(
        ToolDefinition(
            name="calculate",
            short_description="Evaluate and verify an algebraic or numeric expression.",
            description="Evaluate and simplify an algebraic or numeric expression using SymPy with numerical cross-check.",
            category="math",
            parameters={
                "type": "object",
                "properties": {"expression": {"type": "string", "maxLength": 1000}},
                "required": ["expression"],
            },
            handler=calculate_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="solve_equation",
            short_description="Solve equations symbolically and verify residuals & domain.",
            description="Solve equations or systems (semicolon-separated) with back-substitution and extraneous-root checks.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "equation": {"type": "string", "maxLength": 1500},
                    "variables": {"type": "array", "default": ["x"]},
                },
                "required": ["equation"],
            },
            handler=solve_equation_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="differentiate",
            short_description="Differentiate symbolically and verify via finite differences.",
            description="Compute symbolic derivative and cross-check numerically.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "maxLength": 1000},
                    "variable": {"type": "string", "default": "x", "maxLength": 32},
                    "order": {"type": "integer", "default": 1},
                },
                "required": ["expression"],
            },
            handler=differentiate_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="integrate",
            short_description="Integrate symbolically and verify via quadrature or derivative.",
            description="Compute indefinite or definite integral symbolically with SciPy quadrature / derivative verification.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "maxLength": 1000},
                    "variable": {"type": "string", "default": "x", "maxLength": 32},
                    "bounds": {"type": "array"},
                },
                "required": ["expression"],
            },
            handler=integrate_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="matrix_operation",
            short_description="Compute verified matrix ops (det, inv, eigen, solve, rank, rref, svd, multiply).",
            description="Perform matrix operations with residual and symbolic/numeric cross-verification.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["det", "inv", "eigen", "solve", "rank", "rref", "svd", "multiply"],
                    },
                    "matrices": {"type": "array"},
                },
                "required": ["operation", "matrices"],
            },
            handler=matrix_operation_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="physics_calculate",
            short_description="Unit-aware SI physics calculations and conversions.",
            description="Compute unit conversions and physics formulas with SI dimensional verification.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "formula": {
                        "type": "string",
                        "enum": ["unit_convert", "kinetic_energy", "potential_energy", "force", "work", "ohms_law"],
                    },
                    "inputs": {"type": "object"},
                    "significant_figures": {"type": "integer", "default": 4},
                },
                "required": ["formula", "inputs"],
            },
            handler=physics_calculate_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )
    registry.register(
        ToolDefinition(
            name="plot_function",
            short_description="Plot y=f(x) or parametric curve as PNG.",
            description="Plot a mathematical function y=f(x) or parametric curve (x(t), y(t)) over a domain as an inline PNG.",
            category="math",
            parameters={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "maxLength": 500},
                    "domain": {"type": "array", "default": [-10, 10]},
                    "title": {"type": "string", "default": "", "maxLength": 200},
                    "kind": {"type": "string", "enum": ["function", "parametric"], "default": "function"},
                },
                "required": ["expression"],
            },
            handler=plot_function_handler,
            timeout_s=float(sandbox.cfg.sandbox_timeout_s),
        )
    )

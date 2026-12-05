FROM python:3.12-slim

RUN pip install --no-cache-dir \
    "numpy>=2.0" \
    "sympy>=1.13" \
    "scipy>=1.14" \
    "matplotlib>=3.9" \
    "pandas>=2.2"

ENV MPLCONFIGDIR=/tmp/matplotlib \
    MPLBACKEND=Agg \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 65534:65534
ENTRYPOINT ["python3", "-I", "-"]

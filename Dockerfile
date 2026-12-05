FROM python:3.12-slim
RUN pip install --no-cache-dir numpy sympy matplotlib
ENV MPLCONFIGDIR=/tmp/matplotlib OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
ENTRYPOINT ["python","-I","-"]

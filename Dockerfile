FROM python:3.12-slim
WORKDIR /lab
ENV PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 DATA_DIR=/data
RUN mkdir /data && chown 10001:10001 /data
COPY common.py booking.py slots.py credits.py ./
USER 10001:10001
CMD ["python", "booking.py"]

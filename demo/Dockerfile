FROM python:3.13-alpine
RUN pip install --no-cache-dir "pillow>=11,<13"
COPY fake_printer.py /
ENV PYTHONUNBUFFERED=1
CMD ["python3", "/fake_printer.py"]

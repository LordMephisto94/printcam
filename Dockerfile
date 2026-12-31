FROM alexxit/go2rtc:1.10.0 AS go2rtc

FROM python:3.13-alpine
RUN apk add --no-cache ffmpeg setpriv
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY --from=go2rtc /usr/local/bin/go2rtc /usr/local/bin/go2rtc
COPY entrypoint.sh /usr/local/bin/printcam
COPY printcam /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
VOLUME /data
EXPOSE 8090 8091
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD wget -qO /dev/null http://127.0.0.1:8090/static/app.css || exit 1
ENTRYPOINT ["printcam"]
CMD ["run"]

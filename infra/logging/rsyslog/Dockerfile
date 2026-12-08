# rsyslog with omhttp (to VictoriaLogs) and mmjsonparse, for the Simkivo log forwarding example
FROM alpine:3.22
RUN apk add --no-cache rsyslog rsyslog-http rsyslog-mmjsonparse
COPY rsyslog.conf /etc/rsyslog.conf
COPY simkivo.conf /etc/rsyslog.d/simkivo.conf
EXPOSE 514/tcp 514/udp
CMD ["rsyslogd", "-n", "-f", "/etc/rsyslog.conf"]

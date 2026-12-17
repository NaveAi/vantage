FROM alpine:3.20

RUN apk add --no-cache tor \
    && mkdir -p /tmp/tor \
    && chown tor:tor /tmp/tor

COPY torrc /etc/tor/torrc

USER tor

CMD ["tor", "-f", "/etc/tor/torrc"]

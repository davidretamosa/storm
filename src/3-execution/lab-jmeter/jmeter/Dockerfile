FROM eclipse-temurin:21-jre
ARG JMETER_VERSION=5.6.3
# It is downloaded from the Apache CDN (fast). If it no longer has this version (it only keeps the
# latest one), archive.apache.org is used, which has them all but is very slow.
RUN (curl -fsSL https://dlcdn.apache.org/jmeter/binaries/apache-jmeter-${JMETER_VERSION}.tgz \
     || curl -fsSL https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-${JMETER_VERSION}.tgz) \
    | tar -xz -C /opt \
    && mv /opt/apache-jmeter-${JMETER_VERSION} /opt/jmeter
ENV PATH="/opt/jmeter/bin:${PATH}"
WORKDIR /test
ENTRYPOINT ["jmeter"]

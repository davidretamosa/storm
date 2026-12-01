
# STORM Step Load image.
# Build from src/3-execution:
# docker build -f dynamic_controller/Dockerfile -t storm-jmeter-steps:latest .

FROM lab-jmeter:latest AS jmeter-base

FROM eclipse-temurin:21-jdk AS builder

COPY --from=jmeter-base /opt/jmeter /opt/jmeter

WORKDIR /build

COPY dynamic_controller/*.java ./

RUN mkdir -p /build/classes && \
    javac -proc:none \
    -cp "/opt/jmeter/bin/ApacheJMeter.jar:/opt/jmeter/lib/*:/opt/jmeter/lib/ext/*" \
    -d /build/classes ./*.java

FROM lab-jmeter:latest

COPY --from=builder /build/classes /opt/storm/classes

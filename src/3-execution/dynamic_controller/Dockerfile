
# Use the existing STORM JMeter image.
FROM lab-jmeter:latest AS jmeter-base

# Compile the dynamic controller with Java 21.
FROM eclipse-temurin:21-jdk AS builder

COPY --from=jmeter-base /opt/jmeter /opt/jmeter

WORKDIR /build

COPY dynamic_controller/DynamicLoadController.java .
COPY dynamic_controller/ShutdownListener.java .

RUN mkdir -p /build/classes && \
    javac -proc:none \
    -cp "/opt/jmeter/bin/ApacheJMeter.jar:/opt/jmeter/lib/*:/opt/jmeter/lib/ext/*" \
    -d /build/classes \
    DynamicLoadController.java ShutdownListener.java

# Keep the original JMeter runtime and add our controller.
FROM lab-jmeter:latest

COPY --from=builder /build/classes /opt/storm/classes

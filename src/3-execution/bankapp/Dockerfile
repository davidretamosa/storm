# Image of the bankapp (src/1-input/java-app-mock) built from its source code.
# No Java or Maven is needed on the machine: it is compiled inside Docker.
# Usage: ./construir-imagen.sh (prepares the code and builds the "bankapp" image)
FROM maven:3.9-eclipse-temurin-21 AS compilacion
WORKDIR /src
COPY . .
# The Maven cache is reused between builds (dependencies are only downloaded the first time)
RUN --mount=type=cache,target=/root/.m2 mvn -B -q package -DskipTests

FROM eclipse-temurin:21-jre
WORKDIR /app
COPY --from=compilacion /src/target/*.jar /app/app.jar
EXPOSE 8080
CMD ["java", "-jar", "/app/app.jar"]

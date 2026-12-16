# Generic image for any Java application delivered as an executable .jar
# (java -jar app.jar). Used by k8s/desplegar-objetivo.sh --jar <file.jar>.
# The Java version is chosen at build time (--java in desplegar-objetivo.sh, default 21).
ARG JAVA=21
FROM eclipse-temurin:${JAVA}-jre
WORKDIR /app
COPY app.jar /app/app.jar
CMD ["java", "-jar", "/app/app.jar"]

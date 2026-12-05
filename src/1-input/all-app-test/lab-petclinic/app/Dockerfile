
FROM eclipse-temurin:21-jre
WORKDIR /app
COPY app.jar app.jar
EXPOSE 9966
ENTRYPOINT ["java","-jar","/app/app.jar","--server.servlet.context-path=/"]


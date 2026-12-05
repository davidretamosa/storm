#!/bin/bash
# Clona y compila las 6 apps de prueba de STORM, cada una en su commit fijado.
# Uso, desde src/1-input/all-app-test:   ./preparar-apps.sh [petclinic|event|hotel|ecommerce|emp|taskmanager]
# Requisitos: git, JDK 21 y Maven (si la app no trae mvnw). Todas las apps usan H2 en memoria: no hace falta ninguna base de datos.
BASE="$(cd "$(dirname "$0")" && pwd)"

preparar() {  # nombre  url  commit
  local dir="$BASE/$1" url="$2" commit="$3"
  echo "== $1"
  [ -d "$dir/.git" ] || git clone "$url" "$dir" || return 1
  git -C "$dir" checkout -q "$commit" || return 1
  if [ "$1" = "emp" ]; then
    # El .gitignore del autor ignora la carpeta "repository" y no la subió: la recreamos
    mkdir -p "$dir/src/main/java/com/example/ems/repository"
    cat > "$dir/src/main/java/com/example/ems/repository/EmployeeRepository.java" <<'JAVA'
package com.example.ems.repository;

import com.example.ems.model.Employee;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.Optional;

public interface EmployeeRepository extends JpaRepository<Employee, Long> {
    Optional<Employee> findByEmail(String email);

    Page<Employee> findByFirstNameContainingIgnoreCaseOrLastNameContainingIgnoreCaseOrEmailContainingIgnoreCase(
            String firstName, String lastName, String email, Pageable pageable);
}
JAVA
  fi
  if [ -f "$dir/mvnw" ]; then
    (cd "$dir" && chmod +x mvnw && ./mvnw -q -DskipTests package) || return 1
  else
    (cd "$dir" && mvn -q -DskipTests package) || return 1
  fi
  ls "$dir"/target/*.jar | grep -v '\.original$'
}

case "$1" in
  petclinic)   preparar spring-petclinic-rest https://github.com/spring-petclinic/spring-petclinic-rest.git afc8fc1 ;;
  event)       preparar event     https://github.com/hariharan1893/event-management-api.git 71e187c ;;
  hotel)       preparar hotel     https://github.com/DavFilsDev/hotel-reservation-service.git 43da2b6 ;;
  ecommerce)   preparar ecommerce https://github.com/tejasvijain09/ecommerce-spring-boot-api.git 2241bb6 ;;
  emp)         preparar emp       https://github.com/dasBulbul03/EMP_APPLICATION c033ff3 ;;
  taskmanager) preparar taskmanager https://github.com/dionisiusyose/task-manager 2d9fbfa ;;
  "") for a in petclinic event hotel ecommerce emp taskmanager; do "$0" $a; done ;;
  *) echo "Uso: ./preparar-apps.sh [petclinic|event|hotel|ecommerce|emp|taskmanager]"; exit 1 ;;
esac

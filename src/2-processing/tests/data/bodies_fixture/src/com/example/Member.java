package com.example;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;

// The generic test entity: "contact", "slogan" and "nick" cannot be repeated; "handle" can
@Entity
public class Member {
    private Long id;

    @Column(nullable = false)
    private String handle;

    @Column(unique = true)
    private String contact;

    @Column(unique = true)
    private String slogan;

    @Column(unique = true)
    private String nick;
}

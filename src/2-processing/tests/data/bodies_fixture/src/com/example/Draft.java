package com.example;

import jakarta.persistence.Column;

// It is not an @Entity: its @Column(unique) does not have to make anything unique
public class Draft {
    @Column(unique = true)
    private String handle;
}

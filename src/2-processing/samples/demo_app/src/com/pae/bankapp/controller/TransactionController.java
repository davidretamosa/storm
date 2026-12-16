package com.pae.bankapp.controller;

import com.pae.bankapp.dto.TransactionDTO;
import org.springframework.web.bind.annotation.*;

// FOR jar_parser TESTS ONLY: it copies the API of the bank app, but does nothing.
@RestController
@RequestMapping("/api/transactions")
public class TransactionController {

    @GetMapping("/{id}")
    public TransactionDTO get(@PathVariable Long id) { return null; }
}

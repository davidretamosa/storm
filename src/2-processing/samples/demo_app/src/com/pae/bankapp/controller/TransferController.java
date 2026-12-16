package com.pae.bankapp.controller;

import com.pae.bankapp.dto.TransactionDTO;
import com.pae.bankapp.dto.TransferRequest;
import org.springframework.web.bind.annotation.*;

// FOR jar_parser TESTS ONLY: it copies the API of the bank app, but does nothing.
@RestController
@RequestMapping("/api/transfers")
public class TransferController {

    @PostMapping
    public TransactionDTO transfer(@RequestBody TransferRequest request) { return null; }
}

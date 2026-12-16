package com.pae.bankapp.controller;

import com.pae.bankapp.dto.*;
import java.util.List;
import org.springframework.web.bind.annotation.*;

// FOR jar_parser TESTS ONLY: it copies the API of the bank app, but does nothing.
@RestController
@RequestMapping("/api/accounts")
public class AccountController {

    @GetMapping
    public List<AccountDTO> list() { return null; }

    @GetMapping("/{id}")
    public AccountDTO get(@PathVariable Long id) { return null; }

    @GetMapping("/{id}/transactions")
    public List<TransactionDTO> transactions(@PathVariable Long id) { return null; }

    @PostMapping
    public AccountDTO create(@RequestBody AccountDTO account) { return null; }

    @PostMapping("/{id}/deposit")
    public TransactionDTO deposit(@PathVariable Long id, @RequestBody DepositRequest request) { return null; }

    @PostMapping("/{id}/withdraw")
    public TransactionDTO withdraw(@PathVariable Long id, @RequestBody WithdrawRequest request) { return null; }

    // It does not appear in the sample logs: it shows that jar_parser discovers endpoints never used
    @DeleteMapping("/{id}")
    public void close(@PathVariable Long id) { }
}

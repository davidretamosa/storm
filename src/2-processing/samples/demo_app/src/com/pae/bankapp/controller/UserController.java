package com.pae.bankapp.controller;

import com.pae.bankapp.dto.UserDTO;
import java.util.List;
import org.springframework.web.bind.annotation.*;

// FOR jar_parser TESTS ONLY: it copies the API of the bank app, but does nothing.
@RestController
@RequestMapping("/api/users")
public class UserController {

    // Written with @RequestMapping(method = ...) on purpose, to test that form too
    @RequestMapping(method = RequestMethod.GET)
    public List<UserDTO> list() { return null; }

    @GetMapping("/{id}")
    public UserDTO get(@PathVariable Long id) { return null; }

    @PostMapping
    public UserDTO create(@RequestBody UserDTO user) { return null; }
}

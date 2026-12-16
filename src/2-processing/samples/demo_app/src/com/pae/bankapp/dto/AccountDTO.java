package com.pae.bankapp.dto;

import java.math.BigDecimal;
import java.time.LocalDateTime;

// FOR jar_parser TESTS ONLY (in the real app Martina uses Lombok: @Data generates the getters/setters).
public class AccountDTO {
    private Long id;
    private String iban;
    private BigDecimal balance;
    private Long userId;
}

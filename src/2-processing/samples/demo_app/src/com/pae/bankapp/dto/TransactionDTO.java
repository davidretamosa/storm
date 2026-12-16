package com.pae.bankapp.dto;

import java.math.BigDecimal;
import java.time.LocalDateTime;

// FOR jar_parser TESTS ONLY (in the real app Martina uses Lombok: @Data generates the getters/setters).
public class TransactionDTO {
    private Long id;
    private String type;
    private BigDecimal amount;
    private String concept;
    private LocalDateTime timestamp;
}

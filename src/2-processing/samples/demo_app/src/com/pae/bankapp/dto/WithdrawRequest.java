package com.pae.bankapp.dto;

import java.math.BigDecimal;
import java.time.LocalDateTime;

// FOR jar_parser TESTS ONLY (in the real app Martina uses Lombok: @Data generates the getters/setters).
public class WithdrawRequest {
    private BigDecimal amount;
}

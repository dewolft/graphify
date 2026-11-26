package com.example.billing;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;

public class BillingListenerTest {

    private KafkaTemplate<String, String> template;

    @KafkaListener(topics = "test-invoices")
    public void consume(String payload) {
        template.send("test-invoices", payload);
    }
}

package com.example.billing;

import org.springframework.kafka.annotation.KafkaHandler;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

@Component
public class BillingListener {

    @KafkaListener(topics = "invoices", groupId = "billing")
    public void onInvoice(String payload) {
    }

    @KafkaListener(topics = {"payments", BillingTopics.REFUNDS})
    public void onPayment(String payload) {
    }

    @KafkaListener(topics = "${billing.audit-topic:audit}")
    public void onAudit(String payload) {
    }

    @KafkaListener(topicPattern = "billing-.*")
    public void onAnyBilling(String payload) {
    }

    @KafkaListener(topics = "#{'${billing.topics}'.split(',')}")
    public void onConfigured(String payload) {
    }

    @KafkaListener(topics = BillingTopics.UNKNOWN)
    public void onUnknown(String payload) {
    }
}

@KafkaListener(topics = "disputes")
class DisputeListener {

    @KafkaHandler
    public void onDispute(String payload) {
    }
}

package com.example.billing;

import org.apache.kafka.clients.producer.ProducerRecord;
import org.springframework.cloud.stream.function.StreamBridge;
import org.springframework.kafka.core.KafkaTemplate;

public class BillingPublisher {

    private final KafkaTemplate<String, String> template;
    private final StreamBridge bridge;
    private final Mailer mailer;

    public BillingPublisher(KafkaTemplate<String, String> template, StreamBridge bridge, Mailer mailer) {
        this.template = template;
        this.bridge = bridge;
        this.mailer = mailer;
    }

    public void publishInvoice(String payload) {
        template.send("invoice-issued", payload);
    }

    public void publishRefund(String payload) {
        this.template.send(BillingTopics.REFUNDS, payload);
    }

    public void publishReceipt(KafkaTemplate<String, String> producer, String key, String payload) {
        producer.send(new ProducerRecord<>("receipts", key, payload));
    }

    public void publishTo(String topic, String payload) {
        template.send(topic, payload);
    }

    public void announce(String event) {
        bridge.send("invoice-out-0", event);
    }

    public void notifyCustomer(String text) {
        mailer.send("customer-notice", text);
    }
}

package com.example.billing;

import java.util.List;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.kstream.KStream;

public class BillingTopology {

    public void build(StreamsBuilder builder) {
        builder.stream("payments-raw")
            .filter((key, value) -> value != null)
            .to("payments-clean");
        builder.table("customers");
        builder.globalTable("exchange-rates");
        KStream<String, String> refunds = builder.stream(List.of("refunds-eu", "refunds-us"));
        refunds.to("refunds-all");
    }
}

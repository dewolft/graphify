package com.example.orders;

import io.smallrye.mutiny.Multi;
import io.smallrye.reactive.messaging.MutinyEmitter;
import org.eclipse.microprofile.reactive.messaging.Channel;
import org.eclipse.microprofile.reactive.messaging.Emitter;
import org.eclipse.microprofile.reactive.messaging.Incoming;
import org.eclipse.microprofile.reactive.messaging.Outgoing;

public class OrderEvents {

    @Channel("audit")
    Emitter<String> audit;

    @Channel("notifications")
    MutinyEmitter<String> notifications;

    @Channel("prices")
    Multi<Double> prices;

    @Incoming("order-requests")
    @Outgoing("order-events")
    public String process(String request) {
        return request;
    }

    @Incoming(OrderChannels.RETURNS)
    public void onReturn(String payload) {
    }

    @Incoming(ChannelNames.MISSING)
    public void onMissing(String payload) {
    }
}

package com.example.orders;

import io.quarkus.grpc.GrpcService;
import org.eclipse.microprofile.reactive.messaging.Incoming;

@GrpcService
public class OrderEventsTest extends OrderServiceGrpc.OrderServiceImplBase {

    @Incoming("fake-orders")
    public void consume(String payload) {
    }
}

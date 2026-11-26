package com.example.orders;

import com.example.inventory.grpc.Inventory;
import com.example.payments.grpc.PaymentGrpc;
import com.example.shipping.grpc.ShippingGrpc;
import io.grpc.Channel;
import io.quarkus.grpc.GrpcClient;
import jakarta.enterprise.context.ApplicationScoped;

@ApplicationScoped
public class PaymentGateway {

    @GrpcClient("payments")
    PaymentGrpc.PaymentBlockingStub payments;

    @GrpcClient
    Inventory inventory;

    public void ship(Channel channel) {
        ShippingGrpc.ShippingBlockingStub stub = ShippingGrpc.newBlockingStub(channel);
        stub.toString();
    }
}

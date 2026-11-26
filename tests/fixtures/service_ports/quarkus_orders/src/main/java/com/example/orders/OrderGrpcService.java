package com.example.orders;

import com.example.orders.grpc.CancelOrderReply;
import com.example.orders.grpc.CancelOrderRequest;
import com.example.orders.grpc.CreateOrderReply;
import com.example.orders.grpc.CreateOrderRequest;
import com.example.orders.grpc.OrderServiceGrpc;
import io.grpc.stub.StreamObserver;
import io.quarkus.grpc.GrpcService;

@GrpcService
public class OrderGrpcService extends OrderServiceGrpc.OrderServiceImplBase {

    @Override
    public void createOrder(CreateOrderRequest request, StreamObserver<CreateOrderReply> observer) {
        observer.onCompleted();
    }

    @Override
    public void cancelOrder(CancelOrderRequest request, StreamObserver<CancelOrderReply> observer) {
        observer.onCompleted();
    }

    public String describe() {
        return "orders";
    }

    @Override
    protected void finalize() {
    }
}

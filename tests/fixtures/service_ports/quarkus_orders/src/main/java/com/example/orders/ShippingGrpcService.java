package com.example.orders;

import com.example.shipping.grpc.MutinyShippingGrpc;
import com.example.shipping.grpc.ShipReply;
import com.example.shipping.grpc.ShipRequest;
import io.quarkus.grpc.GrpcService;
import io.smallrye.mutiny.Uni;

@GrpcService
public class ShippingGrpcService extends MutinyShippingGrpc.ShippingImplBase {

    @Override
    public Uni<ShipReply> ship(ShipRequest request) {
        return Uni.createFrom().nullItem();
    }
}

package com.example.orders;

import com.example.billing.grpc.Billing;
import com.example.billing.grpc.Invoice;
import com.example.billing.grpc.InvoiceRequest;
import io.quarkus.grpc.GrpcService;
import io.smallrye.mutiny.Uni;

@GrpcService
public class BillingGrpcService implements Billing {

    @Override
    public Uni<Invoice> issueInvoice(InvoiceRequest request) {
        return Uni.createFrom().nullItem();
    }
}

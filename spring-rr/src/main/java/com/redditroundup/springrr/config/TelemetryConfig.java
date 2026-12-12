//package com.redditroundup.springrr.config;
//import io.opentelemetry.api.trace.SpanKind;
//import io.opentelemetry.contrib.sampler.RuleBasedRoutingSampler;
//import io.opentelemetry.sdk.autoconfigure.spi.AutoConfigurationCustomizerProvider;
//import io.opentelemetry.semconv.SemanticAttributes;
//import org.springframework.context.annotation.Bean;
//import org.springframework.context.annotation.Configuration;
//
//@Configuration
//public class TelemetryConfig {
//
//    @Bean
//    public AutoConfigurationCustomizerProvider otelCustomizer() {
//        return p ->
//                p.addSamplerCustomizer(
//                        (fallback, config) ->
//                                RuleBasedRoutingSampler.builder(SpanKind.SERVER, fallback)
//                                        .drop(SemanticAttributes.URL_PATH, "^/actuator")
//                                        .build());
//    }
//}

// from stash: otel
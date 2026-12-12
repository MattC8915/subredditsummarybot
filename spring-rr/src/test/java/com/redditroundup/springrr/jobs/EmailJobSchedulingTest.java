package com.redditroundup.springrr.jobs;

import com.redditroundup.springrr.services.EmailDeliveryService;
import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.AutoConfigurations;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Import;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;

class EmailJobSchedulingTest {
    private final ApplicationContextRunner contextRunner = new ApplicationContextRunner()
            .withConfiguration(AutoConfigurations.of())
            .withBean(EmailDeliveryService.class, () -> mock(EmailDeliveryService.class))
            .withUserConfiguration(EmailJob.class);

    @Test
    void schedulerIsDisabledWhenPropertyIsMissing() {
        contextRunner.run(context -> assertThat(context).doesNotHaveBean(EmailJob.class));
    }

    @Test
    void schedulerIsEnabledWhenPropertyIsTrue() {
        contextRunner
                .withPropertyValues("email.delivery.scheduler.enabled=true")
                .run(context -> assertThat(context).hasSingleBean(EmailJob.class));
    }

    @Test
    void schedulerIsDisabledWhenPropertyIsFalse() {
        contextRunner
                .withPropertyValues("email.delivery.scheduler.enabled=false")
                .run(context -> assertThat(context).doesNotHaveBean(EmailJob.class));
    }


    @Test
    void springSessionJdbcProvidesSchedulingInfrastructure() throws ClassNotFoundException {
        Class<?> sessionCleanupConfiguration = Class.forName(
                "org.springframework.session.jdbc.config.annotation.web.http."
                        + "JdbcHttpSessionConfiguration$SessionCleanupConfiguration"
        );

        assertThat(sessionCleanupConfiguration).hasAnnotation(EnableScheduling.class);
    }

    @Test
    void scheduledPollKeepsThirtyMinuteCadence() throws NoSuchMethodException {
        Scheduled scheduled = EmailJob.class
                .getMethod("scheduledSendMail")
                .getAnnotation(Scheduled.class);

        assertThat(scheduled).isNotNull();
        assertThat(scheduled.fixedRate()).isEqualTo(1000L * 60 * 30);
    }

    @Configuration(proxyBeanMethods = false)
    @Import(EmailJob.class)
    static class SchedulerTestConfiguration {
        @Bean
        EmailDeliveryService emailDeliveryService() {
            return mock(EmailDeliveryService.class);
        }
    }
}

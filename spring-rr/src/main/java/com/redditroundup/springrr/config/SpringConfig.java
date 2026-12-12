package com.redditroundup.springrr.config;

import com.google.common.util.concurrent.ThreadFactoryBuilder;
import com.redditroundup.springrr.filters.MyInterceptor;
import org.springframework.aop.interceptor.AsyncUncaughtExceptionHandler;
import org.springframework.aop.interceptor.SimpleAsyncUncaughtExceptionHandler;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.PropertySource;
import org.springframework.context.event.ApplicationEventMulticaster;
import org.springframework.context.event.SimpleApplicationEventMulticaster;
import org.springframework.context.support.PropertySourcesPlaceholderConfigurer;
import org.springframework.core.task.SimpleAsyncTaskExecutor;
import org.springframework.http.CacheControl;
import org.springframework.scheduling.annotation.AsyncConfigurer;
import org.springframework.scheduling.annotation.EnableAsync;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.web.servlet.config.annotation.CorsRegistry;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.ResourceHandlerRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

import java.util.concurrent.*;
import java.time.Clock;
import java.time.ZoneId;

@Configuration
@EnableAsync
@PropertySource(value = "classpath:application.properties")
public class SpringConfig implements WebMvcConfigurer, AsyncConfigurer {

    @Bean
    public Clock emailDeliveryClock(@Value("${email.delivery.zone:America/New_York}") String deliveryZone) {
        return Clock.system(ZoneId.of(deliveryZone));
    }

    @Bean
    public static PropertySourcesPlaceholderConfigurer propertySourcesPlaceholderConfigurer() {
        return new PropertySourcesPlaceholderConfigurer();
    }

    @Autowired
    MyInterceptor myInterceptor;

//     todo this was causing 'cancelled' requests to /index.html .. but google says setting Cache-Control
//      will increase page speed
//    /**
//     * Add cache control header
//     * @param registry
//     */
//    @Override
//    public void addResourceHandlers(final ResourceHandlerRegistry registry) {
//        registry.addResourceHandler("/static/**")
//                .addResourceLocations("/resources/")
//                .setCacheControl(CacheControl.maxAge(24, TimeUnit.HOURS)
//                        .noTransform()
//                        .mustRevalidate());
//    }
    @Override
    public void addInterceptors(InterceptorRegistry registry) {
        registry.addInterceptor(myInterceptor);
    }

    /**
     * This allows async method execution
     * @return
     */
    @Override
    public Executor getAsyncExecutor() {
        ThreadPoolTaskExecutor executor = new ThreadPoolTaskExecutor();
        executor.setThreadNamePrefix("Async-");
        executor.setCorePoolSize(100);
        executor.setMaxPoolSize(100);
        executor.setQueueCapacity(600);
        executor.initialize();
//        executor.afterPropertiesSet();
        return executor;
    }

    @Bean(name = "redditImport")
    public ExecutorService ch3Executors() {
        int corePoolSize = 6;
        int maxPoolSize = 6;
        int keepAliveTime = 100000;

        return new ThreadPoolExecutor(corePoolSize, maxPoolSize, keepAliveTime, TimeUnit.MILLISECONDS,
                new LinkedBlockingQueue<Runnable>(),
                new ThreadFactoryBuilder()
                        .setDaemon(false)
                        .setNameFormat("abc-parser-t-%d").build());
    }

    @Bean(name = "redditCopy")
    public ExecutorService chExecutors() {
        int corePoolSize = 6;
        int maxPoolSize = 6;
        int keepAliveTime = 100000;

        return new ThreadPoolExecutor(corePoolSize, maxPoolSize, keepAliveTime, TimeUnit.MILLISECONDS,
                new LinkedBlockingQueue<Runnable>(),
                new ThreadFactoryBuilder()
                        .setDaemon(false)
                        .setNameFormat("abc-parser-t-%d").build());
    }

    @Override
    public AsyncUncaughtExceptionHandler getAsyncUncaughtExceptionHandler() {
        return new SimpleAsyncUncaughtExceptionHandler();
    }
}
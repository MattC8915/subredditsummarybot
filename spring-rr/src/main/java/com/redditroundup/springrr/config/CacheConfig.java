package com.redditroundup.springrr.config;

import com.google.common.cache.CacheBuilder;
import org.springframework.cache.Cache;
import org.springframework.cache.CacheManager;
import org.springframework.cache.annotation.CachingConfigurerSupport;
import org.springframework.cache.concurrent.ConcurrentMapCache;
import org.springframework.cache.concurrent.ConcurrentMapCacheManager;
import org.springframework.context.annotation.Configuration;
import org.springframework.cache.annotation.EnableCaching;

import java.util.concurrent.TimeUnit;

@EnableCaching
@Configuration
public class CacheConfig extends CachingConfigurerSupport {

        @Override
        public CacheManager cacheManager() {

            return new ConcurrentMapCacheManager() {
                @Override
                protected Cache createConcurrentMapCache(final String name) {
                    return new ConcurrentMapCache(
                            name,
                            CacheBuilder.newBuilder()
                                    .expireAfterWrite(22, TimeUnit.HOURS)
//                                    .maximumSize(100)
                                    .build()
                                    .asMap(),
                            true
                    );
                }
            };

        }
}
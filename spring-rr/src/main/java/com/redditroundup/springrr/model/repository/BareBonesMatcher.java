package com.redditroundup.springrr.model.repository;

import com.google.gson.annotations.Expose;
import lombok.Getter;
import lombok.Setter;
import java.math.BigInteger;

@Getter
@Setter
public class BareBonesMatcher {

    @Expose
    BigInteger id;

    @Expose
    int priority;

    @Expose
    String displayName;

    @Expose
    String sort;

    @Expose
    String matcherType;

    public BareBonesMatcher(Object[] arr) {
        this.id = (BigInteger) arr[3];
        this.priority = (int) arr[4];
        this.displayName = (String) arr[5];
        this.sort = (String) arr[6];
        this.matcherType = (String) arr[7];
    }

    @Override
    public boolean equals(Object obj) {
        return obj instanceof BareBonesMatcher && this.getId().equals(((BareBonesMatcher) obj).getId());
    }

    @Override
    public int hashCode() {
        return getId().hashCode();
    }
}
package com.redditroundup.springrr.model.entity;

import com.fasterxml.jackson.annotation.JsonSubTypes;
import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationContext;
import com.fasterxml.jackson.databind.JsonDeserializer;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;

@JsonDeserialize(using = PostDeserializer.class)
//@JsonTypeInfo(use = JsonTypeInfo.Id.CLASS)
@JsonSubTypes({
        @JsonSubTypes.Type(OsRedditPost.class),
        @JsonSubTypes.Type(OsRedditComment.class) }
)
public abstract class OsRedditSuper {
    abstract public String getId();
    public OsRedditSuper() {}
}


class PostDeserializer extends JsonDeserializer<OsRedditSuper> {
    @Override
    public OsRedditSuper deserialize(JsonParser jp, DeserializationContext ctxt) throws IOException, JsonProcessingException {
        ObjectMapper mapper = (ObjectMapper) jp.getCodec();
        ObjectNode root = (ObjectNode) mapper.readTree(jp);
        Class<? extends OsRedditSuper> postClass = null;
        if(isPost(root)) {
            postClass = OsRedditPost.class;
        } else {
            postClass = OsRedditComment.class;
        }
        return mapper.convertValue(root, postClass);
    }

    private boolean isPost(ObjectNode root) {
        JsonNode isComment = root.findValue("is_comment");
        return isComment == null || !isComment.asBoolean();
    }
}
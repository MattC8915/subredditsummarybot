package com.redditroundup.springrr.services;

import com.google.api.client.http.*;
import com.google.api.client.http.javanet.NetHttpTransport;
import com.google.api.client.http.json.JsonHttpContent;
import com.google.api.client.json.jackson2.JacksonFactory;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.codehaus.jettison.json.JSONTokener;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.util.List;
import java.util.Map;

@SuppressWarnings("DuplicatedCode")
@Service
public class HttpService {

    @Autowired
    JsonService jsonService;

    public static final HttpTransport HTTP_TRANSPORT = new NetHttpTransport();
    public static final String GET_REQUEST = HttpMethods.GET;
    public static final String PUT_REQUEST = HttpMethods.PUT;
    public static final String POST_REQUEST = HttpMethods.POST;
    public static final String DELETE_REQUEST = HttpMethods.DELETE;

    public HttpRequest prepareRequest(String surl, String token, String body, String httpMethod) throws IOException {
        GenericUrl url = new GenericUrl( surl );
        HttpRequestFactory requestFactory = HTTP_TRANSPORT.createRequestFactory();

        Map map = null;
        HttpRequest request;
        JsonHttpContent content = null;
        switch (httpMethod) {
            case GET_REQUEST:
            case DELETE_REQUEST:
                request = requestFactory.buildRequest(httpMethod, url, null);
                break;
            case PUT_REQUEST:
            case POST_REQUEST:
                if (body != null) {
                    try {
                        map = jsonService.jsonStringToMap(body);
                        content = new JsonHttpContent(new JacksonFactory(), map);
                    } catch (Exception e) {
                        List list = jsonService.jsonStringToList(body);
                        content = new JsonHttpContent(new JacksonFactory(), list);
                    }
                }
                request = requestFactory.buildRequest(httpMethod, url, content);
                request.getHeaders().setContentType("application/json");
                break;
            default:
                return null;
        }

        if (token != null) {
            // add authorization header
            request.getHeaders().setAuthorization("Bearer " + token);
        }

        return request;
    }
    public JSONObject put(final String url, final String body) throws IOException {
        // TODO could use WebClient instead of this
        HttpRequest request = prepareRequest(url, null, body, PUT_REQUEST);
        return sendRequestGetObject(request);
    }

    public JSONObject post(final String url, final String body) throws IOException {
        HttpRequest request = prepareRequest(url, null, body, POST_REQUEST);
        return sendRequestGetObject(request);
    }

    public JSONObject delete(final String url, final String body) throws IOException {
        HttpRequest request = prepareRequest(url, null, body, DELETE_REQUEST);
        return sendRequestGetObject(request);
    }

    public JSONObject get( final String surl, final String token ) throws IOException {
        HttpRequest request = prepareRequest(surl, token, null, GET_REQUEST);
        return sendRequestGetObject(request);
    }

    public JSONArray getArray( final String surl, final String token ) throws IOException {
        HttpRequest request = prepareRequest(surl, token, null, GET_REQUEST);
        return sendRequestGetArray(request);
    }

    public JSONArray sendRequestGetArray(HttpRequest request) throws IOException {
        JSONTokener tokener = sendRequestGetTokener(request);
        try {
            return new JSONArray(tokener);
        } catch (JSONException e) {
            e.printStackTrace();
            return null;
        }
    }

    public JSONObject sendRequestGetObject(HttpRequest request) throws IOException {
        JSONTokener tokener = sendRequestGetTokener(request);
        try {
            return new JSONObject(tokener);
        } catch (JSONException e) {
            e.printStackTrace();
            return null;
        }
    }

    public JSONTokener sendRequestGetTokener(HttpRequest request) throws IOException {
        HttpResponse response = request.execute();

        try {
            if (!response.isSuccessStatusCode()) {
                System.out.println("non success");
            }
            String json = response.parseAsString();
            return new JSONTokener( json );
        } finally {
            response.disconnect();
        }
    }
}
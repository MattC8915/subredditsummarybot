package com.redditroundup.springrr.services;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.redditroundup.springrr.enums.DayToPost;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.enums.EntityProvider;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.owasp.encoder.Encode;
import org.springframework.stereotype.Service;

import java.util.*;

@Service
public class JsonService {
    public JsonService(){}

    private final Gson gson = new GsonBuilder()
            .setPrettyPrinting().excludeFieldsWithoutExposeAnnotation().create();

    private final Gson gsonAllFields = new GsonBuilder()
            .setPrettyPrinting().create();

    @SuppressWarnings("rawtypes")
    public Map jsonStringToMap(String jsonStr) {
        Map map = gson.fromJson(jsonStr, Map.class);
        return map;
    }

    public JSONObject jsonStringtoJSONObject(String jsonStr) throws JSONException {
        Map map = jsonStringToMap(jsonStr);
        return new JSONObject(map);
    }

    public List jsonStringToList(String jsonStr) {
        List map = gson.fromJson(jsonStr, List.class);
        return map;
    }


    public String objectListToJsonString(List<?> object) {
        return gson.toJson(object);
    }

    public String jsonArrayToString(JSONArray array) throws JSONException, IllegalStateException {
        int i = 0;
        ArrayList<String> strList = new ArrayList<>();
        while (i < array.length()) {
            Object nextObject = array.get(i);
            String nextStr = unknownObjectToString(nextObject, true);
            strList.add(nextStr);
            i++;
        }
        String finalVal = String.format("[%s]", String.join(",", strList));
        return finalVal;
    }

    public String jsonObjectToString(JSONObject jsonObject) throws JSONException {
        return recursiveConvertToJson(jsonObject).toString();
    }

    public JSONObject recursiveConvertToJson(JSONObject jsonObject) throws JSONException {
        Iterator iter = jsonObject.keys();
        while (iter.hasNext()) {
            String key = (String) iter.next();
            Object value = jsonObject.get(key);
            Object jsonVal = unknownObjectToJson(value);
            jsonObject.put(key, jsonVal);
        }
        return jsonObject;
    }

    public JSONArray recursiveConvertToJson(JSONArray array) throws JSONException {
        int i = 0;
        JSONArray retArray = new JSONArray();
        while (i < array.length()) {
            Object nextObject = array.get(i);
            nextObject = unknownObjectToJson(nextObject);
            retArray.put(nextObject);
            i++;
        }
        return retArray;
    }

    public String unknownObjectToString(Object object, boolean quoteString) throws JSONException {
        String nextStr;
        if (JSONObject.class.equals(object.getClass())) {
            nextStr = jsonObjectToString((JSONObject) object);
        } else if (JSONArray.class.equals(object.getClass())) {
            nextStr = jsonArrayToString((JSONArray) object);
        } else if (String.class.equals(object.getClass())) {
            nextStr = quoteString
                    ? String.format("\"%s\"", Encode.forHtml((String) object))
                    : Encode.forHtml((String) object);
        } else if (Boolean.class.equals(object.getClass()) || Long.class.equals(object.getClass())
                || Integer.class.equals(object.getClass())) {
            nextStr = object.toString();
        } else {
            nextStr = objectToJsonString(object);
        }
        return nextStr;
    }
    public Object unknownObjectToJson(Object object) throws JSONException {
        if (object instanceof JSONObject) {
            return recursiveConvertToJson((JSONObject) object);
        } else if (object instanceof JSONArray) {
            return recursiveConvertToJson((JSONArray) object);
        } else if (object instanceof String) {
            return object;
//            return Encode.forHtml((String) object);
        } else if (object instanceof Boolean || object instanceof Long
                || object instanceof Integer || object instanceof Double) {
            return object;
        } else if (object instanceof List) {
            return convertToJsonArray((List<?>) object);
        } else {
            return convertToJsonObject(object);
        }
    }

    public String objectToJsonString(Object object) throws JSONException {
        List<Class> classesToUseToString = Arrays.asList(DayToPost.class, DeliveryMethod.class, EntityProvider.class);
        if (classesToUseToString.contains(object.getClass())) {
            return object.toString();
        }
        return jsonObjectToString((JSONObject) convertToJsonObject(object));
    }

    public Object convertToJsonObject(Object object) throws JSONException {
        List<Class> classesToUseToString = Arrays.asList(DayToPost.class, DeliveryMethod.class, EntityProvider.class);
        if (classesToUseToString.contains(object.getClass())) {
            return object.toString();
        }
        String jsonInString = gson.toJson(object);
        try {
            return new JSONObject(jsonInString);
        } catch (JSONException e) {
            e.printStackTrace();
            return null;
        }
    }

    public JSONArray convertToJsonArray(List<?> list) throws JSONException {
        JSONArray array = new JSONArray();
        for (Object o : list) {
            JSONObject jsonObject = (JSONObject) unknownObjectToJson(o);
            array.put(jsonObject);
        }
        return array;
    }

}
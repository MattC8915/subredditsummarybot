package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Roundup;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.stereotype.Component;
import org.springframework.stereotype.Repository;

import javax.persistence.EntityManager;
import javax.persistence.PersistenceContext;
import java.util.Arrays;
import java.util.Calendar;
import java.util.Date;
import java.util.List;

import static com.redditroundup.springrr.enums.Constants.PREMADE_USERNAME;

/**
 * This interface is extended by RoundupRepository, so there isn't any reason to reference this directly.
 */
public interface CustomRoundupRepository {
    List<Roundup> getAllRoundups(String username);
    List<Roundup> getAllRoundups(String username, boolean hidden);
    List<Roundup> getLatestRoundups(String username);
    List<Roundup> getExampleRoundups();
    void incrementViewCount(Long roundupId);
}
// TODO
//  Note: class name is important. It must be <interface name> + Impl
@Cacheable("roundups2")
@Repository
class CustomRoundupRepositoryImpl implements CustomRoundupRepository {

    @PersistenceContext
    EntityManager em;

    public void incrementViewCount(Long roundupId) {
        em.createNativeQuery(
                "UPDATE roundup set views = views + 1 " +
                "WHERE id = :rid")
                .setParameter("rid", roundupId)
                .executeUpdate();
    }

    public List<Roundup> getExampleRoundups() {
        Calendar calendar = Calendar.getInstance();
        calendar.setTime(new Date());
        calendar.add(Calendar.DATE, -14); //2 weeks
        Date twoWeeks = calendar.getTime();
        List<Object> list = Arrays.asList(
                String.format("hiphopheads_%s", PREMADE_USERNAME),
                String.format("baseball_%s", PREMADE_USERNAME),
                String.format("popheads_%s", PREMADE_USERNAME),
                String.format("askhistorians_%s", PREMADE_USERNAME)
        );
        //noinspection unchecked
        return em.createQuery("from Roundup r " +
                        "where r.username in :user " +
                        "AND date > :date " +
                        "and (r.status is null or r.status != 'empty')")
                .setParameter("user", list)
                .setParameter("date", twoWeeks)
                .getResultList();
    }

    @Override
    public List<Roundup> getAllRoundups(String username) {
        //noinspection unchecked
        return em.createQuery("from Roundup r " +
                        "where r.username = :user " +
                        "and (r.status is null or r.status != 'empty')")
                .setParameter("user", username)
                .getResultList();
    }

    @Override
    public List<Roundup> getAllRoundups(String username, boolean hidden) {
        //noinspection unchecked
        return em.createQuery("from Roundup r " +
                        "where r.username = :user " +
                        "and (r.status is null or r.status != 'empty')" +
                        "and r.hidden = :hidden")
                .setParameter("user", username)
                .setParameter("hidden", hidden)
                .getResultList();
    }

    public List<Roundup> getLatestRoundups(String username) {
        //noinspection unchecked
        return em.createNativeQuery(
                "select distinct on (subreddit) * from" +
                "              (select * from roundup" +
                "                        where username = :user" +
                "                        order by date desc) sub" +
                "   where subreddit in " +
                "       (select subreddit from config where username = :user) " +
                "   order by subreddit, date desc ", Roundup.class)
                .setParameter("user", username)
                .getResultList()
        ;
    }
}
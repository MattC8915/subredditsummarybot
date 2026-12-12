package com.redditroundup.springrr.model.repository;

import org.springframework.stereotype.Repository;

import javax.persistence.EntityManager;
import javax.persistence.PersistenceContext;
import javax.persistence.Query;
import java.util.List;
import java.util.stream.Collectors;

public interface CustomRoundupPostRepository {
    List<BareBonesRoundupPost> findAllBareBones(long roundupId);
}

// Note: class name is important. It must be <interface name> + Impl
@Repository
class CustomRoundupPostRepositoryImpl implements CustomRoundupPostRepository {

    @PersistenceContext
    EntityManager em;

    @Override
    public List<BareBonesRoundupPost> findAllBareBones(long roundupId) {

//        Query query = em.createQuery("from RoundupPost rp " +
//                "WHERE rp.roundup.id = ?1");

        Query query = em.createNativeQuery(
                "SELECT rp.roundup_id, rp.post_id, rp.comment_id, " +
                "   rp.matcher_id, m.priority, m.display_name, m.sort, m.matcher_type" +
                " FROM roundup_posts rp " +
                "   LEFT JOIN matcher m on rp.matcher_id = m.id " +
                " WHERE roundup_id = :rid");
        query.setParameter("rid", roundupId);
        List resultList = query.getResultList();
        //noinspection unchecked
        List<BareBonesRoundupPost> collect = (List<BareBonesRoundupPost>) resultList.stream()
                .map(BareBonesRoundupPost::new)
                .collect(Collectors.toList());
        return collect;
    }
}
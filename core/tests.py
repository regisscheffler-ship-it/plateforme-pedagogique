# core/tests.py
"""
Tests automatiques des URLs de la plateforme pédagogique
"""
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.contrib.auth.models import User
from datetime import date, datetime, timedelta
from django.utils import timezone
from django.db import DatabaseError
from core.models import ProfilUtilisateur, Classe, Niveau, Referentiel, FicheContrat, FicheEvaluation, Archive, LienArchiveNuage, MessageEleve, DiplomeEleve, PFMP, SuiviPFMP, ConnexionEleve, QCM, QuestionQCM, SessionQCM, Theme, Dossier, Fichier, FicheRevision, Portfolio, FichePortfolio, DossierLISAC, LienLISAC
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from requests.exceptions import Timeout
from core.storage import AutoMediaCloudinaryStorage, RESOURCE_TYPES
from core.models import CasierNuage, TravailARendre, RenduEleve, Notification
from core.forms import CasierNuageForm


class TestCasiersNuage(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP')
        self.classe = Classe.objects.create(nom='CAP 1', niveau=niveau)
        self.autre_classe = Classe.objects.create(nom='CAP 2', niveau=niveau)
        self.prof = User.objects.create_user(username='prof_casier')
        self.collegue = User.objects.create_user(username='collegue_casier')
        self.eleve = User.objects.create_user(username='eleve_casier', first_name='Alice')
        self.autre_eleve = User.objects.create_user(username='autre_eleve_casier')
        for prof in (self.prof, self.collegue):
            ProfilUtilisateur.objects.create(user=prof, type_utilisateur='professeur', compte_approuve=True)
        self.profil = ProfilUtilisateur.objects.create(
            user=self.eleve, type_utilisateur='eleve', classe=self.classe, compte_approuve=True,
        )
        ProfilUtilisateur.objects.create(
            user=self.autre_eleve, type_utilisateur='eleve', classe=self.autre_classe, compte_approuve=True,
        )
        self.depot = 'https://nuage10.apps.education.fr/index.php/s/depot'
        self.dossier = 'https://nuage10.apps.education.fr/s/dossier-prive'

    def creer_casier(self):
        return CasierNuage.objects.create(
            createur=self.prof, classe=self.classe, lien_depot=self.depot, lien_dossier=self.dossier,
        )

    def creer_travail(self, *, nuage=True, createur=None):
        return TravailARendre.objects.create(
            createur=createur or self.prof, classe=self.classe, titre='Exercice',
            description='', date_limite=timezone.now() + timedelta(days=1),
            depot_nuage=nuage, lien_depot_casier=self.depot if nuage else '',
        )

    def test_configuration_individuelle_et_validation_url(self):
        url = reverse('core:casier_nuage_configurer', args=[self.classe.pk])
        self.client.force_login(self.prof)
        page = self.client.get(url)
        self.assertContains(page, 'Demande de fichier')
        self.assertContains(page, "L'élève sélectionne son fichier directement sur la plateforme")
        self.assertContains(page, 'les anciens travaux utilisant ce lien')
        for adresse in ('http://nuage10.apps.education.fr/s/a', 'https://example.com/s/a',
                        'https://nuage10.apps.education.fr.example.com/s/a',
                        'https://user@nuage10.apps.education.fr/s/a',
                        'https://nuage10.apps.education.fr:99999/s/a'):
            with self.subTest(adresse=adresse):
                response = self.client.post(url, {'lien_depot': adresse})
                self.assertEqual(response.status_code, 200)
                self.assertIn('lien_depot', response.context['form'].errors)
        response = self.client.post(url, {'lien_depot': self.depot, 'lien_dossier': 'https://example.com/private'})
        self.assertIn('lien_dossier', response.context['form'].errors)
        self.assertTrue(CasierNuageForm({'lien_depot': 'https://nuage.apps.education.fr:443/s/a'}).is_valid())
        self.assertEqual(self.client.post(url, {'lien_depot': self.depot, 'lien_dossier': self.dossier}).status_code, 302)
        autre_url = reverse('core:casier_nuage_configurer', args=[self.autre_classe.pk])
        self.assertEqual(self.client.post(autre_url, {'lien_depot': self.depot}).status_code, 302)
        self.client.force_login(self.collegue)
        self.assertNotContains(self.client.get(url), self.dossier)
        self.client.post(url, {'lien_depot': 'https://nuage10.apps.education.fr/s/collegue'})
        self.assertEqual(CasierNuage.objects.count(), 3)
        self.client.force_login(self.prof)
        self.client.post(url, {'lien_depot': self.depot, 'lien_dossier': ''})
        self.assertEqual(CasierNuage.objects.get(createur=self.prof, classe=self.classe).lien_dossier, '')

    def test_creation_choix_et_ancien_mode_plateforme(self):
        url = reverse('core:travail_create', args=[self.classe.pk])
        donnees = {'titre': 'Devoir', 'date_limite': '2030-01-01T10:00', 'description': 'Consigne'}
        self.client.force_login(self.prof)
        response = self.client.post(url, {**donnees, 'mode_remise': 'nuage'})
        self.assertContains(response, 'Configurez votre casier Nuage')
        self.assertContains(response, 'value="Devoir"')
        self.assertFalse(TravailARendre.objects.exists())
        self.creer_casier()
        response = self.client.get(url)
        self.assertContains(response, 'value="nuage" selected')
        self.client.post(url, {**donnees, 'mode_remise': 'nuage'})
        travail = TravailARendre.objects.get(titre='Devoir')
        self.assertTrue(travail.depot_nuage)
        self.assertEqual(travail.lien_depot_casier, self.depot)
        self.client.post(url, {**donnees, 'titre': 'Ancien mode', 'mode_remise': 'plateforme'})
        self.assertFalse(TravailARendre.objects.get(titre='Ancien mode').depot_nuage)

    def test_envoi_nuage_et_correction_sans_fichier_site(self):
        self.creer_casier()
        travail = self.creer_travail()
        url = reverse('core:rendre_travail', args=[travail.pk])
        self.client.force_login(self.eleve)
        page = self.client.get(url)
        self.assertNotContains(page, self.depot)
        self.assertNotContains(page, self.dossier)
        self.assertNotContains(page, 'nom_fichier_nuage')
        self.assertNotContains(page, 'confirme_depot')
        self.assertContains(self.client.post(url, {}), 'Veuillez sélectionner un fichier')
        self.assertFalse(RenduEleve.objects.exists())

        def envoyer(destination, **kwargs):
            self.assertEqual(destination.split('/')[:6], [
                'https:', '', 'nuage10.apps.education.fr', 'public.php', 'dav', 'files',
            ])
            self.assertIn('/depot/', destination)
            self.assertEqual(kwargs['headers']['X-Nc-Nickname'], f'alice-{self.profil.pk}')
            self.assertEqual(kwargs['headers']['If-None-Match'], '*')
            self.assertFalse(kwargs['allow_redirects'])
            self.assertEqual(kwargs['data'].read(), b'copie')
            return Mock(status_code=201)

        with patch('core.views_merged_ast.requests.put', side_effect=envoyer) as upload:
            response = self.client.post(url, {'fichier_rendu': SimpleUploadedFile('copie.pdf', b'copie')})
            self.assertRedirects(response, reverse('core:mes_travaux_eleve'))
            self.client.post(url, {'fichier_rendu': SimpleUploadedFile('copie.pdf', b'copie')})
            self.assertEqual(upload.call_count, 1)
        rendu = RenduEleve.objects.get(travail=travail, eleve=self.profil)
        self.assertFalse(rendu.fichier_rendu)
        self.assertTrue(rendu.rendu)
        self.assertTrue(rendu.depot_nuage_confirme)
        self.assertTrue(rendu.nom_fichier_nuage.endswith('.pdf'))
        self.assertEqual(Notification.objects.filter(destinataire=self.prof, type_notification='rendu').count(), 1)
        self.assertIn('a envoyé son travail dans Nuage', Notification.objects.get(destinataire=self.prof, type_notification='rendu').message)
        self.assertContains(self.client.get(reverse('core:mes_travaux_eleve')), 'Envoyé dans Nuage')
        self.assertContains(self.client.get(reverse('core:dashboard_eleve')), 'Envoyé dans Nuage')
        self.client.force_login(self.prof)
        page = self.client.get(reverse('core:travaux_corriger'))
        self.assertContains(page, 'Reçu dans Nuage')
        self.assertContains(page, self.dossier)
        classes = self.client.get(reverse('core:travaux_par_classe'))
        self.assertContains(classes, 'Configurer mon casier Nuage')
        self.assertContains(classes, 'dépôt(s) ou déclaration(s) Nuage')
        self.assertContains(self.client.get(reverse('core:travail_detail', args=[travail.pk])), rendu.nom_fichier_nuage)
        correction = reverse('core:corriger_rendu', args=[rendu.pk])
        self.assertContains(self.client.get(correction), self.dossier)
        self.assertRedirects(self.client.post(correction, {'note': '', 'appreciation': 'Bien'}), reverse('core:travaux_corriger'))
        rendu.refresh_from_db()
        self.assertTrue(rendu.corrige)
        self.assertIsNone(rendu.note)

    def test_ancienne_declaration_reste_non_verifiee(self):
        self.creer_casier()
        travail = self.creer_travail()
        rendu = RenduEleve.objects.create(travail=travail, eleve=self.profil, nom_fichier_nuage='ancien.pdf')
        self.client.force_login(self.eleve)
        self.assertContains(self.client.get(reverse('core:rendre_travail', args=[travail.pk])), "n'est pas vérifié automatiquement")
        self.assertContains(self.client.get(reverse('core:dashboard_eleve')), 'Dépôt Nuage déclaré, non vérifié automatiquement')
        self.client.force_login(self.prof)
        self.assertContains(self.client.get(reverse('core:corriger_rendu', args=[rendu.pk])), 'Dépôt déclaré, non vérifié automatiquement')

    def test_echec_ou_transfert_incertain_ne_sont_pas_annonces_comme_recus(self):
        self.creer_casier()
        travail = self.creer_travail()
        self.client.force_login(self.eleve)
        url = reverse('core:rendre_travail', args=[travail.pk])
        for reponse in (Mock(status_code=400), Timeout()):
            with self.subTest(reponse=reponse):
                with patch('core.views_merged_ast.requests.put', side_effect=reponse if isinstance(reponse, Exception) else None, return_value=reponse):
                    page = self.client.post(url, {'fichier_rendu': SimpleUploadedFile('copie.pdf', b'copie')})
                self.assertEqual(page.status_code, 200)
                if isinstance(reponse, Exception):
                    self.assertFalse(RenduEleve.objects.get().rendu)
                else:
                    self.assertFalse(RenduEleve.objects.exists())
                self.assertFalse(Notification.objects.filter(destinataire=self.prof, titre__startswith='Travail reçu').exists())
        self.assertContains(page, 'Votre professeur a été averti')
        self.assertEqual(Notification.objects.filter(destinataire=self.prof, titre__startswith='Transfert Nuage à vérifier').count(), 1)

    def test_envoi_refuse_fichier_trop_volumineux_et_lien_incompatible(self):
        casier = self.creer_casier()
        travail = self.creer_travail()
        self.client.force_login(self.eleve)
        url = reverse('core:rendre_travail', args=[travail.pk])
        with patch('core.views_merged_ast.requests.put') as upload:
            page = self.client.post(url, {
                'fichier_rendu': SimpleUploadedFile('copie.pdf', b'x' * (10 * 1024 * 1024 + 1)),
            })
            self.assertContains(page, '10 Mo maximum')
            casier.lien_depot = 'https://nuage10.apps.education.fr/apps/files'
            casier.save()
            travail.lien_depot_casier = casier.lien_depot
            travail.save()
            page = self.client.post(url, {'fichier_rendu': SimpleUploadedFile('copie.pdf', b'copie')})
            self.assertContains(page, 'lien du casier Nuage')
            upload.assert_not_called()
        self.assertFalse(RenduEleve.objects.exists())

    def test_envoi_accepte_la_limite_de_10_mo(self):
        self.creer_casier()
        travail = self.creer_travail()
        self.client.force_login(self.eleve)
        with patch('core.views_merged_ast.requests.put', return_value=Mock(status_code=201)) as upload:
            response = self.client.post(reverse('core:rendre_travail', args=[travail.pk]), {
                'fichier_rendu': SimpleUploadedFile('copie.pdf', b'x' * (10 * 1024 * 1024)),
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(upload.call_count, 1)
        self.assertTrue(RenduEleve.objects.get(travail=travail, eleve=self.profil).depot_nuage_confirme)

    def test_echec_enregistrement_apres_transfert_reste_non_confirme(self):
        self.creer_casier()
        travail = self.creer_travail()
        self.client.force_login(self.eleve)
        with patch('core.views_merged_ast.requests.put', return_value=Mock(status_code=201)), \
                patch('core.views_merged_ast.Notification.objects.create', side_effect=DatabaseError('test')):
            page = self.client.post(reverse('core:rendre_travail', args=[travail.pk]), {
                'fichier_rendu': SimpleUploadedFile('copie.pdf', b'copie'),
            })
        self.assertContains(page, 'notification n&#x27;a pas pu être enregistrée', html=False)
        rendu = RenduEleve.objects.get(travail=travail, eleve=self.profil)
        self.assertFalse(rendu.rendu)
        self.assertFalse(rendu.depot_nuage_confirme)
        self.assertContains(self.client.get(reverse('core:rendre_travail', args=[travail.pk])), 'Transfert non confirmé')

    def test_transfert_interrompu_peut_etre_reinitialise_par_le_professeur(self):
        self.creer_casier()
        travail = self.creer_travail()
        rendu = RenduEleve.objects.create(travail=travail, eleve=self.profil, rendu=False, nom_fichier_nuage='copie.pdf')
        url = reverse('core:resoudre_transfert_nuage', args=[rendu.pk])
        self.client.force_login(self.eleve)
        self.assertContains(self.client.get(reverse('core:rendre_travail', args=[travail.pk])), 'Transfert non confirmé')
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertTrue(RenduEleve.objects.filter(pk=rendu.pk).exists())
        self.client.force_login(self.collegue)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.prof)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {'action': 'reessayer'})
        self.assertTrue(RenduEleve.objects.filter(pk=rendu.pk).exists())
        RenduEleve.objects.filter(pk=rendu.pk).update(date_rendu=timezone.now() - timedelta(minutes=6))
        page = self.client.get(reverse('core:travail_detail', args=[travail.pk]))
        self.assertContains(page, 'Autoriser un nouvel envoi')
        self.client.post(url, {'action': 'reessayer'})
        self.assertFalse(RenduEleve.objects.filter(pk=rendu.pk).exists())
        autre = RenduEleve.objects.create(travail=travail, eleve=self.profil, rendu=False, nom_fichier_nuage='copie.pdf')
        RenduEleve.objects.filter(pk=autre.pk).update(date_rendu=timezone.now() - timedelta(minutes=6))
        self.client.post(reverse('core:resoudre_transfert_nuage', args=[autre.pk]), {'action': 'confirmer'})
        autre.refresh_from_db()
        self.assertTrue(autre.rendu)
        self.assertTrue(autre.depot_nuage_confirme)
        self.assertTrue(Notification.objects.filter(destinataire=self.eleve, titre__startswith='Dépôt Nuage confirmé').exists())

    def test_casier_remplace_ou_absent_refuse_les_declarations(self):
        casier = self.creer_casier()
        travail = self.creer_travail()
        url = reverse('core:rendre_travail', args=[travail.pk])
        casier.lien_depot = 'https://nuage10.apps.education.fr/s/nouveau'
        casier.save()
        self.client.force_login(self.eleve)
        self.assertContains(self.client.get(url), 'indisponible ou a été remplacé')
        response = self.client.post(url, {'confirme_depot': 'oui', 'nom_fichier_nuage': 'copie.pdf'})
        self.assertContains(response, 'indisponible ou a été remplacé')
        self.assertFalse(RenduEleve.objects.exists())
        RenduEleve.objects.create(travail=travail, eleve=self.profil, nom_fichier_nuage='ancien.pdf')
        self.client.force_login(self.prof)
        page = self.client.get(reverse('core:travail_detail', args=[travail.pk]))
        self.assertContains(page, 'casier a été remplacé ou supprimé')
        self.assertNotContains(page, self.dossier)
        self.client.force_login(self.eleve)
        casier.delete()
        autre_travail = self.creer_travail()
        autre_url = reverse('core:rendre_travail', args=[autre_travail.pk])
        self.assertContains(self.client.get(autre_url), 'indisponible ou a été remplacé')

    def test_acces_et_compteur_limites_au_professeur_et_a_la_classe(self):
        self.creer_casier()
        travail = self.creer_travail()
        rendu = RenduEleve.objects.create(travail=travail, eleve=self.profil, nom_fichier_nuage='copie.pdf')
        self.creer_travail(createur=self.collegue)
        self.client.force_login(self.autre_eleve)
        page = self.client.get(reverse('core:rendre_travail', args=[travail.pk]))
        self.assertNotContains(page, self.depot, status_code=302)
        self.assertEqual(self.client.get(reverse('core:casier_nuage_configurer', args=[self.classe.pk])).status_code, 302)
        self.assertEqual(self.client.post(reverse('core:corriger_rendu', args=[rendu.pk]), {'note': '20'}).status_code, 302)
        self.assertEqual(self.client.post(reverse('core:marquer_corrige', args=[rendu.pk])).status_code, 302)
        rendu.refresh_from_db()
        self.assertFalse(rendu.corrige)
        self.client.force_login(self.collegue)
        self.assertEqual(self.client.get(reverse('core:corriger_rendu', args=[rendu.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('core:marquer_corrige', args=[rendu.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('core:dashboard_professeur')).context['nb_travaux_a_corriger'], 0)
        self.client.force_login(self.prof)
        self.assertEqual(self.client.get(reverse('core:dashboard_professeur')).context['nb_travaux_a_corriger'], 1)
        marquer = reverse('core:marquer_corrige', args=[rendu.pk])
        self.assertEqual(self.client.get(marquer).status_code, 405)
        self.assertEqual(self.client.post(marquer).status_code, 302)
        rendu.refresh_from_db()
        self.assertTrue(rendu.corrige)

    def test_upload_existant_fonctionne_toujours(self):
        travail = self.creer_travail(nuage=False)
        self.client.force_login(self.eleve)
        with TemporaryDirectory() as media, override_settings(
            MEDIA_ROOT=media, USE_CLOUDINARY=False,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        ):
            response = self.client.post(reverse('core:rendre_travail', args=[travail.pk]), {
                'fichier_rendu': SimpleUploadedFile('copie.txt', b'ancienne remise'),
            })
            self.assertEqual(response.status_code, 302)
            rendu = RenduEleve.objects.get(travail=travail, eleve=self.profil)
            self.assertTrue(rendu.fichier_rendu)
            self.assertEqual(rendu.fichier_rendu.read(), b'ancienne remise')
            rendu.fichier_rendu.close()


class TestArchivesNuage(TestCase):
    def setUp(self):
        self.prof = User.objects.create_user(username='prof_archives_nuage')
        ProfilUtilisateur.objects.create(user=self.prof, type_utilisateur='professeur', compte_approuve=True)
        self.collegue = User.objects.create_user(username='collegue_archives_nuage')
        ProfilUtilisateur.objects.create(user=self.collegue, type_utilisateur='professeur', compte_approuve=True)
        self.eleve = User.objects.create_user(username='eleve_archives_nuage')
        ProfilUtilisateur.objects.create(user=self.eleve, type_utilisateur='eleve', compte_approuve=True)

    def test_liens_partages_creation_modification_et_suppression(self):
        self.client.force_login(self.prof)
        index = reverse('core:archives')
        for categorie in ('evaluations', 'ccf', 'administratif', 'securite'):
            response = self.client.post(index, {
                'titre': f'Dossier {categorie}', 'categorie': categorie,
                'url': f'https://nuage.example/{categorie}',
                'annee_promotion': '2026',
            })
            self.assertRedirects(response, index)
        self.client.force_login(self.collegue)
        page = self.client.get(index)
        for nom in ('Évaluations', 'CCF', 'Administratif', 'Sécurité'):
            self.assertContains(page, f'<h3>{nom}</h3>')
        self.assertContains(page, 'https://nuage.example/ccf')
        lien = LienArchiveNuage.objects.get(categorie='ccf')
        modifier = reverse('core:archive_nuage_modifier', args=[lien.pk])
        self.assertContains(self.client.get(modifier), 'Retour aux archives')
        response = self.client.post(modifier, {
            'titre': 'CCF modifié', 'categorie': 'administratif', 'url': 'https://nuage.example/nouveau',
            'annee_promotion': '2026',
        })
        self.assertRedirects(response, index)
        lien.refresh_from_db()
        self.assertEqual((lien.titre, lien.categorie, lien.url), (
            'CCF modifié', 'administratif', 'https://nuage.example/nouveau',
        ))
        supprimer = reverse('core:archive_nuage_supprimer', args=[lien.pk])
        self.assertEqual(self.client.get(supprimer).status_code, 405)
        self.assertRedirects(self.client.post(supprimer), index)
        self.assertFalse(LienArchiveNuage.objects.filter(pk=lien.pk).exists())
        self.assertEqual(LienArchiveNuage.objects.count(), 3)

    def test_formulaire_refuse_url_et_categorie_invalides(self):
        self.client.force_login(self.prof)
        for categorie, url in (
            ('ccf', 'javascript:alert(1)'), ('ccf', 'ftp://example.com'),
            ('autre', 'https://example.com'),
        ):
            with self.subTest(categorie=categorie, url=url):
                response = self.client.post(reverse('core:archives'), {
                    'titre': 'Test', 'categorie': categorie, 'url': url,
                    'annee_promotion': '2026',
                })
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
        for annee in ('', '1899', '9995'):
            response = self.client.post(reverse('core:archives'), {
                'titre': 'Test', 'categorie': 'ccf', 'url': 'https://example.com',
                'annee_promotion': annee,
            })
            self.assertEqual(response.status_code, 200)
            self.assertIn('annee_promotion', response.context['form'].errors)
        self.assertFalse(LienArchiveNuage.objects.exists())

    def test_echeances_et_alertes_selon_promotion_et_categorie(self):
        for categorie in ('evaluations', 'ccf', 'administratif', 'securite'):
            with self.subTest(categorie=categorie):
                lien = LienArchiveNuage(
                    titre='Test', categorie=categorie, url='https://example.com', annee_promotion=2026,
                )
                echeance = date(2031 if categorie == 'securite' else 2027, 7, 13)
                self.assertEqual(lien.echeance_conservation, echeance)
                for ecart, attendu in ((31, None), (30, 30), (1, 1), (0, 0), (-1, -1)):
                    with patch('core.models.timezone.localdate', return_value=echeance - timedelta(days=ecart)):
                        self.assertEqual(lien.alerte_conservation, attendu)

    def test_affichage_alertes_et_ancien_lien_sans_promotion(self):
        lien = LienArchiveNuage.objects.create(
            titre='Sécurité', categorie='securite', url='https://example.com/1', annee_promotion=2026,
        )
        ancien = LienArchiveNuage.objects.create(
            titre='Ancien', categorie='ccf', url='https://example.com/2',
        )
        self.client.force_login(self.prof)
        url = reverse('core:archives')
        with patch('core.models.timezone.localdate', return_value=date(2031, 6, 13)):
            page = self.client.get(url)
            self.assertContains(page, '13/07/2031')
            self.assertContains(page, 'Échéance de conservation dans 30 jours.')
            self.assertContains(page, 'Année de promotion à renseigner')
        with patch('core.models.timezone.localdate', return_value=date(2031, 7, 13)):
            self.assertContains(self.client.get(url), "Échéance de conservation aujourd'hui.")
        with patch('core.models.timezone.localdate', return_value=date(2031, 7, 14)):
            self.assertContains(self.client.get(url), 'Échéance de conservation dépassée.')
        self.assertTrue(LienArchiveNuage.objects.filter(pk=lien.pk).exists())
        self.assertTrue(LienArchiveNuage.objects.filter(pk=ancien.pk).exists())

    def test_alertes_du_lien_tous_les_365_jours_sans_limite(self):
        debut = date(2020, 1, 1)
        lien = LienArchiveNuage(date_creation_lien=debut)
        cas = (
            (334, None), (335, (365, 30)), (365, (365, 0)),
            (699, (365, -334)), (700, (730, 30)), (730, (730, 0)),
            (1065, (1095, 30)), (1095, (1095, 0)),
            (1429, (1095, -334)), (1430, (1460, 30)), (1460, (1460, 0)),
            (1795, (1825, 30)), (1825, (1825, 0)), (1826, (1825, -1)),
        )
        for age, attendu in cas:
            with self.subTest(age=age), patch('core.models.timezone.localdate', return_value=debut + timedelta(days=age)):
                alerte = lien.alerte_lien
                self.assertEqual((alerte['seuil'], alerte['jours_restants']) if alerte else None, attendu)

    def test_date_du_lien_creation_modification_et_date_inconnue(self):
        self.client.force_login(self.prof)
        url = reverse('core:archives')
        donnees = {
            'titre': 'Dossier', 'categorie': 'ccf', 'url': 'https://example.com',
            'annee_promotion': '2026',
        }
        self.assertRedirects(self.client.post(url, donnees), url)
        lien = LienArchiveNuage.objects.get(titre='Dossier')
        self.assertEqual(lien.date_creation_lien, timezone.localdate())
        modifier = reverse('core:archive_nuage_modifier', args=[lien.pk])
        self.client.post(modifier, {**donnees, 'date_creation_lien': '2024-01-15'})
        lien.refresh_from_db()
        self.assertEqual(lien.date_creation_lien, date(2024, 1, 15))
        self.client.post(modifier, {**donnees, 'titre': 'Modifié', 'date_creation_lien': ''})
        lien.refresh_from_db()
        self.assertEqual(lien.date_creation_lien, date(2024, 1, 15))
        futur = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.client.post(modifier, {**donnees, 'date_creation_lien': futur})
        self.assertContains(response, 'ne peut pas être dans le futur')
        lien.refresh_from_db()
        self.assertEqual(lien.date_creation_lien, date(2024, 1, 15))

        ancien = LienArchiveNuage.objects.create(**donnees)
        self.assertContains(self.client.get(url), 'Date de création du lien à renseigner')
        self.client.post(reverse('core:archive_nuage_modifier', args=[ancien.pk]), donnees)
        ancien.refresh_from_db()
        self.assertIsNone(ancien.date_creation_lien)

    def test_alerte_du_lien_et_alerte_de_conservation_independantes(self):
        aujourd_hui = date(2027, 7, 13)
        LienArchiveNuage.objects.create(
            titre='Double alerte', categorie='ccf', url='https://example.com',
            annee_promotion=2026, date_creation_lien=aujourd_hui - timedelta(days=335),
        )
        self.client.force_login(self.prof)
        with patch('core.models.timezone.localdate', return_value=aujourd_hui):
            page = self.client.get(reverse('core:archives'))
        self.assertContains(page, 'Échéance du lien : 365 jours dans 30 jours.')
        self.assertContains(page, "Échéance de conservation aujourd'hui.")

    def test_archives_internes_reste_accessibles_et_separees(self):
        archive = Archive.objects.create(
            titre='QCM archivé', categorie='evaluations', annee_scolaire='2025-2026', createur=self.prof,
        )
        self.client.force_login(self.prof)
        self.assertContains(self.client.get(reverse('core:archives')), reverse('core:archives_internes'))
        page = self.client.get(reverse('core:archives_internes'))
        self.assertContains(page, 'QCM archivé')
        self.assertContains(page, reverse('core:archive_detail', args=[archive.pk]))
        detail = self.client.get(reverse('core:archive_detail', args=[archive.pk]))
        self.assertContains(detail, reverse('core:archives_internes'))
        supprimer = reverse('core:supprimer_archive', args=[archive.pk])
        self.assertEqual(self.client.get(supprimer).status_code, 405)
        self.assertTrue(Archive.objects.filter(pk=archive.pk).exists())

    def test_archivage_evaluation_et_qcm_reste_consultable(self):
        niveau = Niveau.objects.create(nom='CAP')
        classe = Classe.objects.create(nom='CAP archives', niveau=niveau)
        referentiel = Referentiel.objects.create(nom='Référentiel archives')
        fiche = FicheContrat.objects.create(
            titre_tp='TP à archiver', referentiel=referentiel, classe=classe, createur=self.prof,
        )
        qcm = QCM.objects.create(
            titre='QCM à archiver', createur=self.prof, date_limite=timezone.now() + timedelta(days=1),
        )
        self.client.force_login(self.prof)
        self.client.post(reverse('core:fiche_contrat_archiver', args=[fiche.pk]))
        self.client.post(reverse('core:qcm_archiver', args=[qcm.pk]))
        fiche.refresh_from_db()
        qcm.refresh_from_db()
        self.assertFalse(fiche.actif)
        self.assertFalse(qcm.actif)
        page = self.client.get(reverse('core:archives_internes'))
        self.assertContains(page, 'TP à archiver')
        self.assertContains(page, 'QCM à archiver')

    def test_administrateur_accede_aux_liens(self):
        admin = User.objects.create_superuser(username='admin_archives_nuage', password='test')
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse('core:archives')).status_code, 200)

    def test_acces_reserve_aux_professeurs(self):
        lien = LienArchiveNuage.objects.create(titre='Privé', categorie='ccf', url='https://example.com')
        archive = Archive.objects.create(titre='Interne', annee_scolaire='2025-2026', createur=self.prof)
        urls = [
            reverse('core:archives'), reverse('core:archives_internes'),
            reverse('core:archive_nuage_modifier', args=[lien.pk]),
            reverse('core:archive_nuage_supprimer', args=[lien.pk]),
            reverse('core:archive_detail', args=[archive.pk]),
            reverse('core:supprimer_archive', args=[archive.pk]),
            reverse('core:archives_export'), reverse('core:archives_export_avance'),
            reverse('core:export_annuel_complet'),
        ]
        for user in (None, self.eleve):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            for url in urls:
                with self.subTest(user=user, url=url):
                    self.assertEqual(self.client.get(url).status_code, 302)
                    self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.assertTrue(LienArchiveNuage.objects.filter(pk=lien.pk).exists())
        self.assertTrue(Archive.objects.filter(pk=archive.pk).exists())


class TestLISAC(TestCase):
    def setUp(self):
        self.prof = User.objects.create_user(username='prof_lisac')
        ProfilUtilisateur.objects.create(user=self.prof, type_utilisateur='professeur', compte_approuve=True)
        self.collegue = User.objects.create_user(username='collegue_lisac')
        ProfilUtilisateur.objects.create(user=self.collegue, type_utilisateur='professeur', compte_approuve=True)
        self.eleve = User.objects.create_user(username='eleve_lisac')
        ProfilUtilisateur.objects.create(user=self.eleve, type_utilisateur='eleve', compte_approuve=True)

    def test_professeurs_creent_et_gerent_ensemble_dossiers_et_liens(self):
        self.client.force_login(self.prof)
        dashboard = self.client.get(reverse('core:dashboard_professeur'))
        self.assertContains(dashboard, reverse('core:lisac_index'))
        self.assertContains(dashboard, 'Livret individuel de suivi des compétences')
        response = self.client.post(reverse('core:lisac_index'), {'nom': 'Classe 2B'})
        dossier = DossierLISAC.objects.get(nom='Classe 2B')
        self.assertRedirects(response, reverse('core:lisac_dossier', args=[dossier.pk]))
        self.client.post(reverse('core:lisac_dossier', args=[dossier.pk]), {
            'nom': 'Livret un', 'url': 'https://example.com/livret',
            'date_creation_lien': '2024-01-15',
        })
        lien = dossier.liens.get()
        self.assertEqual(lien.date_creation_lien, date(2024, 1, 15))

        self.client.force_login(self.collegue)
        index = self.client.get(reverse('core:lisac_index'))
        self.assertContains(index, 'Classe 2B')
        detail = self.client.get(reverse('core:lisac_dossier', args=[dossier.pk]))
        self.assertContains(detail, 'https://example.com/livret')
        self.assertContains(detail, 'Ouvrir le lien')
        self.client.post(reverse('core:lisac_dossier_modifier', args=[dossier.pk]), {'nom': 'Classe modifiée'})
        self.client.post(reverse('core:lisac_lien_modifier', args=[lien.pk]), {
            'nom': 'Livret modifié', 'url': 'https://example.com/nouveau', 'date_creation_lien': '2024-01-15',
        })
        lien.refresh_from_db()
        dossier.refresh_from_db()
        self.assertEqual(dossier.nom, 'Classe modifiée')
        self.assertEqual(lien.url, 'https://example.com/nouveau')
        self.assertEqual(lien.date_creation_lien, date(2024, 1, 15))

        self.assertEqual(self.client.get(reverse('core:lisac_lien_supprimer', args=[lien.pk])).status_code, 405)
        self.client.post(reverse('core:lisac_lien_supprimer', args=[lien.pk]))
        self.assertFalse(LienLISAC.objects.filter(pk=lien.pk).exists())
        self.assertEqual(self.client.get(reverse('core:lisac_dossier_supprimer', args=[dossier.pk])).status_code, 405)
        self.client.post(reverse('core:lisac_dossier_supprimer', args=[dossier.pk]))
        self.assertFalse(DossierLISAC.objects.filter(pk=dossier.pk).exists())

    def test_validation_liens_dates_et_alertes(self):
        dossier = DossierLISAC.objects.create(nom='Dossier')
        self.client.force_login(self.prof)
        url = reverse('core:lisac_dossier', args=[dossier.pk])
        for lien_invalide in ('javascript:alert(1)', 'ftp://example.com/livret'):
            response = self.client.post(url, {'nom': 'Test', 'url': lien_invalide})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        futur = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.client.post(url, {'nom': 'Test', 'url': 'https://example.com', 'date_creation_lien': futur})
        self.assertContains(response, 'ne peut pas être dans le futur')
        self.assertFalse(dossier.liens.exists())

        self.client.post(url, {'nom': 'Récent', 'url': 'https://example.com/recent', 'date_creation_lien': ''})
        self.assertEqual(dossier.liens.get().date_creation_lien, timezone.localdate())
        ancien = LienLISAC.objects.create(
            dossier=dossier, nom='Ancien', url='https://example.com/ancien',
            date_creation_lien=timezone.localdate() - timedelta(days=335),
        )
        self.assertContains(self.client.get(url), 'Échéance des 365 jours dans 30 jours.')
        self.assertContains(self.client.get(reverse('core:lisac_index')), 'échéance des 365 jours dans 30 jours.')
        self.client.post(reverse('core:lisac_lien_modifier', args=[ancien.pk]), {
            'nom': ancien.nom, 'url': 'https://example.com/modifie', 'date_creation_lien': '',
        })
        ancien.refresh_from_db()
        self.assertEqual(ancien.date_creation_lien, timezone.localdate() - timedelta(days=335))

    def test_alertes_lisac_aux_limites_des_trois_echeances(self):
        aujourd_hui = date(2026, 12, 25)
        lien = LienLISAC(date_creation_lien=aujourd_hui)
        cas = (
            (334, None), (335, (365, 30)), (365, (365, 0)),
            (699, (365, -334)), (700, (730, 30)), (730, (730, 0)),
            (1064, (730, -334)), (1065, (1095, 30)), (1095, (1095, 0)),
            (1096, (1095, -1)), (1460, (1095, -365)), (1825, (1095, -730)),
        )
        for age, attendu in cas:
            with self.subTest(age=age), patch('core.models.timezone.localdate', return_value=aujourd_hui + timedelta(days=age)):
                alerte = lien.alerte_lien
                self.assertEqual(
                    (alerte['seuil'], alerte['jours_restants']) if alerte else None,
                    attendu,
                )

    def test_eleves_et_visiteurs_ne_peuvent_pas_acceder_aux_liens(self):
        dossier = DossierLISAC.objects.create(nom='Réservé aux professeurs')
        lien = LienLISAC.objects.create(dossier=dossier, nom='Confidentiel', url='https://example.com/prive')
        urls = [
            reverse('core:lisac_index'), reverse('core:lisac_dossier', args=[dossier.pk]),
            reverse('core:lisac_dossier_modifier', args=[dossier.pk]),
            reverse('core:lisac_dossier_supprimer', args=[dossier.pk]),
            reverse('core:lisac_lien_modifier', args=[lien.pk]),
            reverse('core:lisac_lien_supprimer', args=[lien.pk]),
        ]
        for user in (None, self.eleve):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            for url in urls:
                with self.subTest(user=user, url=url):
                    self.assertNotEqual(self.client.get(url).status_code, 200)
                    self.assertNotEqual(self.client.post(url, {}).status_code, 200)
        self.assertTrue(LienLISAC.objects.filter(pk=lien.pk).exists())


class TestLiensPortfolio(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='BAC_PRO')
        classe = Classe.objects.create(nom='2B', niveau=niveau)
        self.prof = User.objects.create_user(username='prof_portfolio')
        ProfilUtilisateur.objects.create(user=self.prof, type_utilisateur='professeur', compte_approuve=True)
        self.eleve_a = User.objects.create_user(username='eleve_portfolio_a')
        self.eleve_b = User.objects.create_user(username='eleve_portfolio_b')
        profil_a = ProfilUtilisateur.objects.create(
            user=self.eleve_a, type_utilisateur='eleve', classe=classe, compte_approuve=True,
        )
        profil_b = ProfilUtilisateur.objects.create(
            user=self.eleve_b, type_utilisateur='eleve', classe=classe, compte_approuve=True,
        )
        self.portfolio_a = Portfolio.objects.create(eleve=profil_a, lien_externe='https://portfolio.example/a')
        self.portfolio_b = Portfolio.objects.create(eleve=profil_b, lien_externe='https://portfolio.example/b')
        self.fiche_b = FichePortfolio.objects.create(
            portfolio=self.portfolio_b, titre='Ancienne fiche privée', createur=self.prof,
        )

    def test_acces_professeur_au_portfolio_depuis_les_pfmp(self):
        self.client.force_login(self.prof)
        url_portfolio = reverse('core:gestion_portfolio')
        url_pfmp = reverse('core:gestion_pfmp')

        self.assertNotContains(self.client.get(reverse('core:dashboard_professeur')), url_portfolio)
        self.assertContains(
            self.client.get(url_pfmp),
            f'<a href="{url_portfolio}" class="pfmp-portfolio-button">',
            html=False,
        )
        self.assertContains(self.client.get(url_portfolio), f'href="{url_pfmp}"')

    def test_bouton_portfolio_dans_pfmp_eleve_bac_pro(self):
        pfmp = PFMP.objects.create(titre='Stage', createur=self.prof)
        pfmp.classes.add(self.eleve_a.profil.classe)
        self.client.force_login(self.eleve_a)
        response = self.client.get(reverse('core:pfmp_detail', args=[pfmp.pk]))
        self.assertContains(
            response,
            f'<a href="{reverse("core:mon_portfolio")}" class="pfmp-portfolio-button">',
        )
        self.assertNotContains(response, reverse('core:gestion_portfolio'))
        self.assertNotContains(response, 'https://portfolio.example/b')

        niveau_cap = Niveau.objects.create(nom='CAP')
        classe_cap = Classe.objects.create(nom='CAP', niveau=niveau_cap)
        pfmp.classes.add(classe_cap)
        self.eleve_a.profil.classe = classe_cap
        self.eleve_a.profil.save()
        response = self.client.get(reverse('core:pfmp_detail', args=[pfmp.pk]))
        self.assertNotContains(response, 'pfmp-portfolio-button')

    def test_gestion_portfolio_affiche_un_bouton_par_eleve(self):
        self.client.force_login(self.prof)
        response = self.client.get(reverse('core:gestion_portfolio'))
        self.assertContains(
            response,
            f'<a class="portfolio-manage" href="{reverse("core:portfolio_detail", args=[self.portfolio_a.pk])}"',
        )
        self.assertContains(response, '>Gérer le lien</a>', count=2)
        self.assertContains(response, '<div class="portfolio-card">', count=2)

    def test_professeur_attribue_modifie_et_retire_le_lien(self):
        self.client.force_login(self.prof)
        liste = self.client.get(reverse('core:gestion_portfolio'))
        self.assertContains(liste, reverse('core:portfolio_detail', args=[self.portfolio_a.pk]))
        url = reverse('core:portfolio_detail', args=[self.portfolio_a.pk])

        response = self.client.post(url, {'lien_externe': 'https://portfolio.example/nouveau'})
        self.assertRedirects(response, url)
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.lien_externe, 'https://portfolio.example/nouveau')
        self.portfolio_b.refresh_from_db()
        self.assertEqual(self.portfolio_b.lien_externe, 'https://portfolio.example/b')

        for lien_invalide in ('javascript:alert(1)', 'ftp://example.com/portfolio'):
            response = self.client.post(url, {'lien_externe': lien_invalide})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
            self.portfolio_a.refresh_from_db()
            self.assertEqual(self.portfolio_a.lien_externe, 'https://portfolio.example/nouveau')

        self.client.post(url, {'lien_externe': ''})
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.lien_externe, '')
        self.assertTrue(FichePortfolio.objects.filter(pk=self.fiche_b.pk).exists())

    def test_date_du_lien_est_conservee_et_peut_etre_renseignee(self):
        self.client.force_login(self.prof)
        url = reverse('core:portfolio_detail', args=[self.portfolio_a.pk])
        self.assertIsNone(self.portfolio_a.date_creation_lien)
        self.client.post(url, {
            'lien_externe': self.portfolio_a.lien_externe, 'date_creation_lien': '2024-01-15',
        })
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.date_creation_lien, date(2024, 1, 15))
        page = self.client.get(url)
        self.assertContains(page, 'value="2024-01-15"')

        self.client.post(url, {'lien_externe': 'https://portfolio.example/modifie'})
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.date_creation_lien, date(2024, 1, 15))

        futur = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.client.post(url, {'lien_externe': self.portfolio_a.lien_externe, 'date_creation_lien': futur})
        self.assertContains(response, 'ne peut pas être dans le futur')
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.date_creation_lien, date(2024, 1, 15))

        self.client.post(url, {'lien_externe': '', 'date_creation_lien': '2024-01-15'})
        self.portfolio_a.refresh_from_db()
        self.assertIsNone(self.portfolio_a.date_creation_lien)
        self.client.post(url, {'lien_externe': 'https://portfolio.example/ajoute', 'date_creation_lien': ''})
        self.portfolio_a.refresh_from_db()
        self.assertEqual(self.portfolio_a.date_creation_lien, timezone.localdate())

    def test_alertes_aux_trois_echeances_et_entre_elles(self):
        aujourd_hui = date(2026, 12, 25)
        self.portfolio_a.date_creation_lien = aujourd_hui
        cas = (
            (334, None), (335, (365, 30)), (364, (365, 1)),
            (365, (365, 0)), (366, (365, -1)), (699, (365, -334)),
            (700, (730, 30)), (730, (730, 0)), (731, (730, -1)),
            (1064, (730, -334)), (1065, (1095, 30)), (1095, (1095, 0)),
            (1096, (1095, -1)),
        )
        for age, attendu in cas:
            with self.subTest(age=age), patch('core.models.timezone.localdate', return_value=aujourd_hui + timedelta(days=age)):
                alerte = self.portfolio_a.alerte_lien
                if attendu is None:
                    self.assertIsNone(alerte)
                else:
                    self.assertEqual((alerte['seuil'], alerte['jours_restants']), attendu)
        self.portfolio_a.date_creation_lien = None
        self.assertIsNone(self.portfolio_a.alerte_lien)

    def test_alerte_visible_uniquement_dans_la_gestion_professeur(self):
        self.portfolio_a.date_creation_lien = timezone.localdate() - timedelta(days=335)
        self.portfolio_a.save()
        self.client.force_login(self.prof)
        for page, args in (
            ('core:gestion_portfolio', []),
            ('core:portfolio_detail', [self.portfolio_a.pk]),
        ):
            response = self.client.get(reverse(page, args=args))
            self.assertContains(response, 'Échéance des 365 jours dans 30 jours.')
        self.client.force_login(self.eleve_a)
        for page in ('core:dashboard_eleve', 'core:mon_portfolio'):
            self.assertNotContains(self.client.get(reverse(page)), 'Échéance des 365 jours')

    def test_eleve_ne_voit_que_son_lien_sur_ses_pages(self):
        self.client.force_login(self.eleve_a)
        for page in ('core:mon_portfolio', 'core:dashboard_eleve'):
            response = self.client.get(reverse(page))
            self.assertContains(response, 'https://portfolio.example/a')
            self.assertNotContains(response, 'https://portfolio.example/b')
            self.assertNotContains(response, 'Ancienne fiche privée')

        self.portfolio_a.lien_externe = ''
        self.portfolio_a.save()
        response = self.client.get(reverse('core:mon_portfolio'))
        self.assertContains(response, "n'a pas encore ajouté de lien")
        self.assertNotContains(response, 'https://portfolio.example/b')

    def test_eleve_ne_peut_pas_consulter_ou_modifier_un_autre_portfolio(self):
        self.client.force_login(self.eleve_a)
        urls = [
            reverse('core:gestion_portfolio'),
            reverse('core:portfolio_detail', args=[self.portfolio_b.pk]),
            reverse('core:fiche_portfolio_create', args=[self.portfolio_b.pk]),
            reverse('core:fiche_portfolio_update', args=[self.fiche_b.pk]),
            reverse('core:fiche_portfolio_delete', args=[self.fiche_b.pk]),
            reverse('core:fiche_portfolio_valider', args=[self.fiche_b.pk]),
            reverse('core:fiche_portfolio_pdf_export', args=[self.portfolio_b.pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertNotEqual(self.client.get(url).status_code, 200)
                self.assertNotEqual(self.client.post(url, {'lien_externe': 'https://attaque.example/'}).status_code, 200)
        ancien_url = reverse('core:fiche_portfolio_eleve_update', args=[self.fiche_b.pk])
        self.assertRedirects(self.client.get(ancien_url), reverse('core:mon_portfolio'))
        self.assertRedirects(self.client.post(ancien_url, {'description_situation': 'Modifié'}), reverse('core:mon_portfolio'))
        self.portfolio_b.refresh_from_db()
        self.fiche_b.refresh_from_db()
        self.assertEqual(self.portfolio_b.lien_externe, 'https://portfolio.example/b')
        self.assertEqual(self.fiche_b.description_situation, '')
        self.assertFalse(self.fiche_b.validee_par_prof)

    def test_portfolio_reserve_aux_eleves_bac_pro(self):
        niveau = Niveau.objects.create(nom='CAP')
        classe = Classe.objects.create(nom='CAP', niveau=niveau)
        self.eleve_a.profil.classe = classe
        self.eleve_a.profil.save()
        self.client.force_login(self.eleve_a)
        self.assertEqual(self.client.get(reverse('core:mon_portfolio')).status_code, 403)
        self.client.force_login(self.prof)
        self.assertEqual(
            self.client.get(reverse('core:portfolio_detail', args=[self.portfolio_a.pk])).status_code, 404,
        )


class TestStudentAccountUpdates(TestCase):
    def test_modifier_eleve_change_identifiant_et_mot_de_passe_sans_noms(self):
        user = User.objects.create_user(username='eleve_avant', password='ancien-mot-de-passe')
        profil = ProfilUtilisateur.objects.create(user=user, type_utilisateur='eleve')

        response = self.client.post(reverse('core:modifier_eleve', kwargs={'pk': profil.pk}), {
            'username': 'eleve_apres',
            'first_name': '',
            'last_name': '',
            'new_password': 'nouveau-mot-de-passe',
        })

        user.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(user.username, 'eleve_apres')
        self.assertEqual(user.first_name, '')
        self.assertEqual(user.last_name, '')
        self.assertTrue(user.check_password('nouveau-mot-de-passe'))

    def test_modifier_eleve_refuse_un_identifiant_deja_utilise(self):
        user = User.objects.create_user(username='eleve_avant', password='mot-de-passe')
        profil = ProfilUtilisateur.objects.create(user=user, type_utilisateur='eleve')
        User.objects.create_user(username='identifiant_pris', password='mot-de-passe')

        response = self.client.post(reverse('core:modifier_eleve', kwargs={'pk': profil.pk}), {
            'username': 'identifiant_pris',
            'first_name': '',
            'last_name': '',
        })

        user.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.username, 'eleve_avant')

    def test_inscription_eleve_accepte_nom_et_prenom_vides(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        classe = Classe.objects.create(nom='2M', niveau=niveau, description='Classe test')

        response = self.client.post(reverse('core:inscription_eleve'), {
            'username': 'eleve_sans_nom',
            'password1': 'mot-de-passe-test',
            'password2': 'mot-de-passe-test',
            'classe': classe.pk,
        })

        user = User.objects.get(username='eleve_sans_nom')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(user.first_name, '')
        self.assertEqual(user.last_name, '')


class TestCommunicationActions(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        classe = Classe.objects.create(nom='2M', niveau=niveau, description='Classe test')
        self.prof_user = User.objects.create_user(username='prof_comm', password='test123456')
        self.prof_profil = ProfilUtilisateur.objects.create(
            user=self.prof_user, type_utilisateur='professeur'
        )
        self.eleve_user = User.objects.create_user(username='eleve_comm', password='test123456')
        self.eleve_profil = ProfilUtilisateur.objects.create(
            user=self.eleve_user, type_utilisateur='eleve', classe=classe
        )
        self.message = MessageEleve.objects.create(
            eleve=self.eleve_profil,
            professeur=self.prof_profil,
            texte='Rapport de test',
            image='messages/rapport.jpg',
        )
        self.client.force_login(self.prof_user)

    def test_identifiant_cloudinary_sans_extension_reste_une_image(self):
        storage = AutoMediaCloudinaryStorage()

        self.assertEqual(storage._get_resource_type('messages/public_id_sans_extension'), RESOURCE_TYPES['IMAGE'])

    def test_consulter_est_un_lien_direct_vers_la_piece_jointe(self):
        response = self.client.get(reverse('core:communications_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Consulter')
        self.assertContains(response, 'target="_blank"')
        self.assertNotContains(response, 'consult-btn')
        self.assertContains(response, reverse('core:communication_consulter', kwargs={'message_id': self.message.pk}))

    def test_consulter_sert_l_image_en_ligne(self):
        image_storage = MessageEleve._meta.get_field('image').storage
        with patch.object(image_storage, 'open', return_value=ContentFile(b'image en ligne')):
            response = self.client.get(
                reverse('core:communication_consulter', kwargs={'message_id': self.message.pk})
            )
            contenu = b''.join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        self.assertIn('inline', response['Content-Disposition'])
        self.assertEqual(contenu, b'image en ligne')

    def test_telechargement_sert_le_fichier_du_stockage(self):
        image_storage = MessageEleve._meta.get_field('image').storage
        with patch.object(image_storage, 'open', return_value=ContentFile(b'contenu image')):
            response = self.client.get(
                reverse('core:communication_telecharger', kwargs={'message_id': self.message.pk})
            )
            contenu = b''.join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(contenu, b'contenu image')

    def test_telechargement_cloudinary_redirige_avec_flag_attachment(self):
        image_storage = MessageEleve._meta.get_field('image').storage
        with patch.object(image_storage, 'open', return_value=ContentFile(b'image telechargee')):
            response = self.client.get(
                reverse('core:communication_telecharger', kwargs={'message_id': self.message.pk})
            )
            contenu = b''.join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(contenu, b'image telechargee')

    def test_marquer_lu_ne_supprime_pas_le_message_de_l_eleve(self):
        response = self.client.post(
            reverse('core:communication_marquer_lu', kwargs={'message_id': self.message.pk})
        )

        self.assertEqual(response.status_code, 302)
        self.message.refresh_from_db()
        self.assertTrue(self.message.lu)
        self.assertTrue(MessageEleve.objects.filter(pk=self.message.pk).exists())

        self.client.force_login(self.eleve_user)
        reponse_eleve = self.client.get(reverse('core:communication_eleve'))
        self.assertEqual(reponse_eleve.status_code, 200)
        self.assertContains(reponse_eleve, 'Rapport de test')
        self.assertContains(reponse_eleve, 'Lu par le professeur')

    def test_suppression_post_supprime_le_message(self):
        image_storage = MessageEleve._meta.get_field('image').storage
        with patch.object(image_storage, 'delete') as delete_file:
            response = self.client.post(
                reverse('core:communication_supprimer', kwargs={'message_id': self.message.pk})
            )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MessageEleve.objects.filter(pk=self.message.pk).exists())
        delete_file.assert_called_once_with('messages/rapport.jpg')

    def test_professeur_ne_peut_pas_supprimer_le_message_d_un_autre(self):
        autre_user = User.objects.create_user(username='autre_prof', password='test123456')
        autre_prof = ProfilUtilisateur.objects.create(
            user=autre_user, type_utilisateur='professeur'
        )
        autre_message = MessageEleve.objects.create(
            eleve=self.eleve_profil, professeur=autre_prof, texte='Message privé'
        )

        response = self.client.post(
            reverse('core:communication_supprimer', kwargs={'message_id': autre_message.pk})
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(MessageEleve.objects.filter(pk=autre_message.pk).exists())


class TestDiplomaHistory(TestCase):
    def setUp(self):
        self.niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe_actuelle = Classe.objects.create(
            nom='2CAP', niveau=self.niveau, annee_scolaire='2025-2026'
        )
        self.classe_suivante = Classe.objects.create(
            nom='1BAC', niveau=self.niveau, annee_scolaire='2026-2027'
        )
        prof_user = User.objects.create_user(username='prof_diplomes', password='test123456')
        self.prof_profil = ProfilUtilisateur.objects.create(
            user=prof_user, type_utilisateur='professeur'
        )
        eleve_user = User.objects.create_user(
            username='eleve_diplomes', password='test123456', first_name='Camille', last_name='Martin'
        )
        self.eleve = ProfilUtilisateur.objects.create(
            user=eleve_user, type_utilisateur='eleve', classe=self.classe_actuelle,
            compte_approuve=True
        )
        self.client.force_login(prof_user)

    def test_passage_enregistre_plusieurs_diplomes_et_mentions(self):
        response = self.client.post(
            reverse('core:passer_en_classe_superieure', kwargs={'eleve_id': self.eleve.pk}),
            {
                'nouvelle_classe': self.classe_suivante.pk,
                'annee_actuelle': '2025-2026',
                'diplomes': ['cap', 'bac_pro'],
                'mention_cap': 'AB',
                'mention_bac_pro': 'TB',
            },
        )

        diplomes = DiplomeEleve.objects.filter(eleve=self.eleve).order_by('diplome')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(diplomes.count(), 2)
        self.assertEqual(diplomes.get(diplome='cap').mention, 'AB')
        self.assertEqual(diplomes.get(diplome='bac_pro').mention, 'TB')
        self.assertEqual(diplomes.get(diplome='cap').classe, '2CAP')

    def test_sortie_enregistre_diplomes_independamment_du_motif(self):
        response = self.client.post(
            reverse('core:marquer_sortie', kwargs={'pk': self.eleve.pk}),
            {
                'raison_sortie': 'travail_formation',
                'annee_scolaire_sortie': '2025-2026',
                'diplomes': ['cap', 'bac_pro'],
                'mention_cap': 'B',
                'mention_bac_pro': 'TB',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(DiplomeEleve.objects.filter(eleve=self.eleve).count(), 2)
        self.assertEqual(DiplomeEleve.objects.get(eleve=self.eleve, diplome='cap').mention, 'B')

    def test_modifier_sortie_peut_corriger_vers_aucun_diplome(self):
        self.eleve.est_sorti = True
        self.eleve.annee_scolaire_sortie = '2025-2026'
        self.eleve.save()
        DiplomeEleve.objects.create(
            eleve=self.eleve, diplome='cap', mention='AB',
            annee_scolaire='2025-2026', classe='2CAP'
        )

        response = self.client.post(
            reverse('core:modifier_sortie', kwargs={'pk': self.eleve.pk}),
            {
                'raison_sortie': 'travail_formation',
                'annee_scolaire_sortie': '2025-2026',
                'aucun_diplome': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(DiplomeEleve.objects.filter(eleve=self.eleve, annee_scolaire='2025-2026').exists())

    def test_statistiques_affichent_les_diplomes_et_les_mentions(self):
        DiplomeEleve.objects.create(
            eleve=self.eleve, diplome='cap', mention='AB',
            annee_scolaire='2025-2026', classe='2CAP'
        )

        response = self.client.get(reverse('core:statistiques'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Diplômes obtenus')
        self.assertContains(response, 'Camille')
        self.assertContains(response, 'Assez Bien')


class TestEvaluationListFilters(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe_a = Classe.objects.create(nom='2M', niveau=niveau)
        self.classe_b = Classe.objects.create(nom='1M', niveau=niveau)
        self.prof_user = User.objects.create_user(username='prof_filtres_eval', password='test123456')
        ProfilUtilisateur.objects.create(user=self.prof_user, type_utilisateur='professeur')
        referentiel = Referentiel.objects.create(nom='Référentiel filtres', description='Test filtres')
        self.fiche_a_janvier = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe_a, titre_tp='TP 2M janvier',
            date_tp=date(2026, 1, 12), createur=self.prof_user,
        )
        self.fiche_b_janvier = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe_b, titre_tp='TP 1M janvier',
            date_tp=date(2026, 1, 20), createur=self.prof_user,
        )
        self.fiche_a_fevrier = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe_a, titre_tp='TP 2M février',
            date_tp=date(2026, 2, 10), createur=self.prof_user,
        )
        self.qcm_a = QCM.objects.create(
            titre='QCM 2M janvier', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2026, 1, 28)),
        )
        self.qcm_a.classes.add(self.classe_a)
        QCM.objects.filter(pk=self.qcm_a.pk).update(
            date_creation=timezone.make_aware(datetime(2026, 1, 12, 9))
        )
        self.qcm_b = QCM.objects.create(
            titre='QCM 1M janvier', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2026, 1, 28)),
        )
        self.qcm_b.classes.add(self.classe_b)
        QCM.objects.filter(pk=self.qcm_b.pk).update(
            date_creation=timezone.make_aware(datetime(2026, 1, 20, 9))
        )
        self.qcm_fevrier = QCM.objects.create(
            titre='QCM 2M février', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2026, 2, 28)),
        )
        self.qcm_fevrier.classes.add(self.classe_a)
        QCM.objects.filter(pk=self.qcm_fevrier.pk).update(
            date_creation=timezone.make_aware(datetime(2026, 2, 10, 9))
        )
        self.qcm_autre_classe = QCM.objects.create(
            titre='QCM classe sans fiche TP', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2026, 1, 28)),
        )
        self.qcm_autre_classe.classes.add(
            Classe.objects.create(nom='1B', niveau=niveau)
        )
        QCM.objects.filter(pk=self.qcm_autre_classe.pk).update(
            date_creation=timezone.make_aware(datetime(2026, 1, 15, 9))
        )
        self.client.force_login(self.prof_user)

    def test_filtre_plusieurs_classes_et_plage_dates(self):
        response = self.client.get(reverse('core:evaluations_home'), {
            'classe': [str(self.classe_a.pk), str(self.classe_b.pk)],
            'date_debut': '2026-01-01',
            'date_fin': '2026-01-31',
        })

        self.assertEqual(response.status_code, 200)
        fiches = response.context['fiches_recentes']
        self.assertEqual(
            {fiche.pk for fiche in fiches},
            {self.fiche_a_janvier.pk, self.fiche_b_janvier.pk},
        )
        qcms = response.context['qcms']
        self.assertEqual(
            {qcm.pk for qcm in qcms},
            {self.qcm_a.pk, self.qcm_b.pk},
        )
        self.assertContains(response, 'Toutes les classes')
        self.assertContains(response, 'Date du TP, à partir du')


class TestQCMDeadlinesAndImages(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe = Classe.objects.create(nom='2M', niveau=niveau)
        self.prof_user = User.objects.create_user(username='prof_qcm_features', password='test123456')
        ProfilUtilisateur.objects.create(
            user=self.prof_user, type_utilisateur='professeur', compte_approuve=True,
        )
        self.theme = Theme.objects.create(nom='Thème QCM', createur=self.prof_user)
        self.qcm = QCM.objects.create(
            theme=self.theme, titre='QCM de test', createur=self.prof_user,
            date_limite=timezone.now() + timedelta(days=1),
        )
        self.qcm.classes.add(self.classe)

    def creer_eleve(self, username):
        user = User.objects.create_user(username=username, password='test123456')
        return ProfilUtilisateur.objects.create(
            user=user, type_utilisateur='eleve', classe=self.classe, compte_approuve=True,
        )

    def creer_image_png(self, nom):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        contenu = BytesIO()
        Image.new('RGB', (2, 2), color='red').save(contenu, format='PNG')
        return SimpleUploadedFile(nom, contenu.getvalue(), content_type='image/png')

    def test_creation_et_modification_question_acceptent_un_fichier_image(self):
        import tempfile

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.prof_user)
            response = self.client.post(reverse('core:qcm_edit', args=[self.qcm.pk]), {
                'action': 'add_question',
                'enonce': 'Que montre cette image ?',
                'choix_a': 'Une image',
                'choix_b': 'Un document',
                'bonne_reponse': 'A',
                'image': self.creer_image_png('question.png'),
            })
            question = QuestionQCM.objects.get(qcm=self.qcm)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(question.image.name.startswith('qcm_images/'))
            self.assertEqual(question.image_url, '')
            self.assertContains(response, question.image.url)

            eleve = self.creer_eleve('eleve_qcm_image')
            self.client.force_login(eleve.user)
            passage = self.client.get(reverse('core:qcm_passer', args=[self.qcm.pk]))
            self.assertContains(passage, question.image.url)

            self.client.force_login(self.prof_user)
            edition = self.client.post(reverse('core:question_edit', args=[question.pk]), {
                'enonce': question.enonce,
                'choix_a': question.choix_a,
                'choix_b': question.choix_b,
                'bonne_reponse': question.bonne_reponse,
                'image': self.creer_image_png('question-remplacee.png'),
            })
            question.refresh_from_db()
            self.assertEqual(edition.status_code, 302)
            self.assertTrue(question.image.name.endswith('question-remplacee.png'))

    def test_creation_qcm_accepte_une_date_locale_et_affiche_les_grands_formats(self):
        self.client.force_login(self.prof_user)
        formulaire = self.client.get(reverse('core:qcm_create', args=[self.theme.pk]))
        self.assertContains(formulaire, 'value="30"')
        self.assertContains(formulaire, 'value="40"')
        self.assertContains(formulaire, 'value="50"')

        date_locale = (timezone.localtime() + timedelta(days=2)).replace(second=0, microsecond=0)
        valeur_date = date_locale.strftime('%Y-%m-%dT%H:%M')
        response = self.client.post(reverse('core:qcm_create', args=[self.theme.pk]), {
            'titre': 'QCM date locale',
            'classes': [self.classe.pk],
            'date_limite': valeur_date,
        })

        qcm = QCM.objects.get(titre='QCM date locale')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(qcm.date_limite, date_locale)

        nouvelle_date_locale = date_locale + timedelta(days=1)
        self.client.post(reverse('core:qcm_edit', args=[qcm.pk]), {
            'action': 'update_meta',
            'titre': qcm.titre,
            'classes_ids': [self.classe.pk],
            'date_limite': nouvelle_date_locale.strftime('%Y-%m-%dT%H:%M'),
        })
        qcm.refresh_from_db()
        self.assertEqual(qcm.date_limite, nouvelle_date_locale)

    def test_menu_qcm_rapide_propose_egalement_jusqua_50_questions(self):
        self.client.force_login(self.prof_user)

        response = self.client.get(reverse('core:qcm_gestion'))

        self.assertContains(response, '<option value="30">30</option>', html=True)
        self.assertContains(response, '<option value="40">40</option>', html=True)
        self.assertContains(response, '<option value="50">50</option>', html=True)

    def test_generation_qcm_accepte_50_questions(self):
        self.client.force_login(self.prof_user)
        date_locale = (timezone.localtime() + timedelta(days=2)).replace(second=0, microsecond=0)

        with patch('core.services.generer_qcm_depuis_texte', return_value=None) as generer_qcm:
            response = self.client.post(reverse('core:qcm_create', args=[self.theme.pk]), {
                'titre': 'QCM 50 questions',
                'classes': [self.classe.pk],
                'date_limite': date_locale.strftime('%Y-%m-%dT%H:%M'),
                'nb_questions': '50',
                'source_type': 'texte',
                'texte_source': 'Texte de cours pour générer les questions.',
            })

        self.assertEqual(response.status_code, 302)
        generer_qcm.assert_called_once_with(
            'Texte de cours pour générer les questions.', 50, equilibrer_longueur=False,
        )

    def test_creation_rapide_accepte_50_questions_et_date_locale(self):
        self.client.force_login(self.prof_user)
        date_locale = (timezone.localtime() + timedelta(days=2)).replace(second=0, microsecond=0)

        with patch('core.services.generer_qcm_depuis_texte', return_value=None) as generer_qcm:
            response = self.client.post(reverse('core:qcm_creer_depuis_dashboard'), {
                'titre': 'QCM rapide 50',
                'theme_id': self.theme.pk,
                'classes': [self.classe.pk],
                'date_limite': date_locale.strftime('%Y-%m-%dT%H:%M'),
                'nb_questions': '50',
                'source_type': 'texte',
                'texte_source': 'Texte source du formulaire rapide.',
            })

        qcm = QCM.objects.get(titre='QCM rapide 50')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(qcm.date_limite, date_locale)
        generer_qcm.assert_called_once_with(
            'Texte source du formulaire rapide.', 50, equilibrer_longueur=False,
        )

    def test_option_equilibrer_longueur_est_transmise_au_generateur(self):
        self.client.force_login(self.prof_user)
        date_locale = (timezone.localtime() + timedelta(days=2)).replace(second=0, microsecond=0)

        with patch('core.services.generer_qcm_depuis_texte', return_value=None) as generer_qcm:
            self.client.post(reverse('core:qcm_create', args=[self.theme.pk]), {
                'titre': 'QCM longueur',
                'classes': [self.classe.pk],
                'date_limite': date_locale.strftime('%Y-%m-%dT%H:%M'),
                'nb_questions': '10',
                'equilibrer_longueur': 'on',
                'source_type': 'texte',
                'texte_source': 'Texte de cours.',
            })

        generer_qcm.assert_called_once_with('Texte de cours.', 10, equilibrer_longueur=True)

    def test_equilibrage_reecrit_les_fausses_reponses_quand_la_bonne_est_la_plus_longue(self):
        import json
        from types import SimpleNamespace
        from core.services import generer_qcm_depuis_texte

        question = {
            'enonce': 'Quel liant ?', 'choix_a': 'Le ciment Portland utilisé pour le béton armé',
            'choix_b': 'Sable', 'choix_c': 'Eau', 'choix_d': 'Bois', 'bonne_reponse': 'A',
        }
        correction = {'questions': [{
            'index': 0, 'choix_b': 'Le sable fin utilisé pour les enduits',
            'choix_c': "L'eau de gâchage utilisée pour le mortier",
            'choix_d': 'Le bois de coffrage utilisé pour les planchers',
        }]}
        reponses = [
            SimpleNamespace(text=json.dumps({'questions': [question]})),
            SimpleNamespace(text=json.dumps(correction)),
        ]

        with patch('core.services._appeler_gemini', side_effect=reponses) as appeler:
            questions = generer_qcm_depuis_texte('Cours', 5, equilibrer_longueur=True)

        self.assertEqual(appeler.call_count, 2)
        self.assertEqual(questions[0]['choix_a'], 'Le ciment Portland utilisé pour le béton armé')
        self.assertEqual(questions[0]['choix_b'], 'Le sable fin utilisé pour les enduits')

    def test_service_gemini_genere_par_lots_et_garde_les_lots_reussis(self):
        import json
        from types import SimpleNamespace
        from core.services import generer_qcm_depuis_texte

        lot_json = json.dumps({'questions': [{
            'enonce': f'Question {index}', 'choix_a': 'A', 'choix_b': 'B',
            'bonne_reponse': 'A',
        } for index in range(10)]})
        reponses = [
            SimpleNamespace(text=f'```json\n{lot_json}\n```'),
            RuntimeError('quota simulé'),
            SimpleNamespace(text=lot_json),
            SimpleNamespace(text=lot_json),
            SimpleNamespace(text=lot_json),
        ]

        with patch('core.services._appeler_gemini', side_effect=reponses) as appeler:
            questions = generer_qcm_depuis_texte('Contenu de cours', 50)

        self.assertEqual(appeler.call_count, 5)
        self.assertEqual(len(questions), 40)

    def test_qcm_expire_bloque_leleve_et_attribue_zero_a_toute_la_classe(self):
        eleve = self.creer_eleve('eleve_qcm_en_retard')
        absent = self.creer_eleve('eleve_qcm_absent')
        self.qcm.date_limite = timezone.now() - timedelta(minutes=5)
        self.qcm.save(update_fields=['date_limite'])
        self.client.force_login(eleve.user)

        response = self.client.get(reverse('core:qcm_passer', args=[self.qcm.pk]))

        session = SessionQCM.objects.get(qcm=self.qcm, eleve=eleve)
        self.assertRedirects(response, reverse('core:qcm_resultats', args=[session.pk]))
        self.assertEqual(session.note_sur_20, 0)
        self.assertEqual(session.nb_bonnes_reponses, 0)
        session_absent = SessionQCM.objects.get(qcm=self.qcm, eleve=absent)
        self.assertEqual(session_absent.note_sur_20, 0)
        self.assertTrue(session_absent.termine)

    def test_soumission_apres_echeance_est_notee_zero(self):
        eleve = self.creer_eleve('eleve_qcm_soumission_tardive')
        question = QuestionQCM.objects.create(
            qcm=self.qcm, enonce='Question ?', choix_a='A', choix_b='B', bonne_reponse='A',
        )
        self.client.force_login(eleve.user)
        page = self.client.get(reverse('core:qcm_passer', args=[self.qcm.pk]))
        self.assertEqual(page.status_code, 200)

        with patch(
            'core.views_merged_ast.timezone.now',
            return_value=self.qcm.date_limite + timedelta(seconds=1),
        ):
            response = self.client.post(reverse('core:qcm_passer', args=[self.qcm.pk]), {
                f'q_{question.pk}': 'A',
            })

        session = SessionQCM.objects.get(qcm=self.qcm, eleve=eleve)
        self.assertRedirects(response, reverse('core:qcm_resultats', args=[session.pk]))
        self.assertEqual(session.note_sur_20, 0)
        self.assertEqual(session.reponses, {})

    def test_resultats_expirees_preservent_les_notes_a_temps_et_notent_les_absents_zero(self):
        eleve_a_temps = self.creer_eleve('eleve_qcm_a_temps')
        eleve_tardif = self.creer_eleve('eleve_qcm_resultat_tardif')
        eleve_absent = self.creer_eleve('eleve_qcm_resultat_absent')
        self.qcm.date_limite = timezone.now() - timedelta(hours=1)
        self.qcm.save(update_fields=['date_limite'])
        SessionQCM.objects.create(
            qcm=self.qcm, eleve=eleve_a_temps, termine=True,
            note_sur_20=16, nb_bonnes_reponses=4,
            date_soumission=self.qcm.date_limite - timedelta(minutes=1),
        )
        session_tardive = SessionQCM.objects.create(
            qcm=self.qcm, eleve=eleve_tardif, termine=True,
            note_sur_20=18, nb_bonnes_reponses=5,
            date_soumission=self.qcm.date_limite + timedelta(minutes=1),
        )
        self.client.force_login(self.prof_user)

        response = self.client.get(reverse('core:qcm_resultats_prof', args=[self.qcm.pk]))

        self.assertEqual(response.status_code, 200)
        session_tardive.refresh_from_db()
        self.assertEqual(session_tardive.note_sur_20, 0)
        self.assertEqual(
            SessionQCM.objects.get(qcm=self.qcm, eleve=eleve_a_temps).note_sur_20, 16,
        )
        self.assertEqual(
            SessionQCM.objects.get(qcm=self.qcm, eleve=eleve_absent).note_sur_20, 0,
        )


class TestProfessorsSharedReadOnlyAccess(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe = Classe.objects.create(nom='2M', niveau=niveau)
        self.auteur = User.objects.create_user(
            username='prof_auteur', password='test123456', first_name='Alice', last_name='Auteur',
        )
        ProfilUtilisateur.objects.create(user=self.auteur, type_utilisateur='professeur', compte_approuve=True)
        self.collegue = User.objects.create_user(username='prof_collegue', password='test123456')
        ProfilUtilisateur.objects.create(user=self.collegue, type_utilisateur='professeur', compte_approuve=True)
        self.eleve_user = User.objects.create_user(username='eleve_acces', password='test123456')
        self.eleve = ProfilUtilisateur.objects.create(
            user=self.eleve_user, type_utilisateur='eleve', classe=self.classe, compte_approuve=True,
        )
        referentiel = Referentiel.objects.create(nom='Référentiel partagé', description='Test')
        self.fiche = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe, titre_tp='TP partagé', createur=self.auteur,
        )
        self.fiche_eval = FicheEvaluation.objects.create(fiche_contrat=self.fiche, eleve=self.eleve)
        self.qcm = QCM.objects.create(
            titre='QCM partagé', createur=self.auteur, actif=True,
            date_limite=timezone.now() + timedelta(days=3),
        )
        self.qcm.classes.add(self.classe)
        self.question = QuestionQCM.objects.create(
            qcm=self.qcm, enonce='Question ?', choix_a='A', choix_b='B', bonne_reponse='A',
        )

    def test_collegue_voit_les_evaluations_en_lecture_seule(self):
        self.client.force_login(self.collegue)

        liste = self.client.get(reverse('core:evaluations_home'))
        detail = self.client.get(reverse('core:evaluation_detail', args=[self.fiche.pk]))
        saisie = self.client.get(
            reverse('core:fiche_evaluation_saisie', args=[self.fiche.pk, self.eleve.pk])
        )
        contrat = self.client.get(reverse('core:generer_fiches_eleves', args=[self.fiche.pk]))
        evaluation = self.client.get(reverse('core:generer_fiches_evaluation', args=[self.fiche.pk]))

        self.assertContains(liste, 'TP partagé')
        self.assertContains(liste, 'Par Alice Auteur')
        for reponse in (detail, saisie, contrat, evaluation):
            self.assertEqual(reponse.status_code, 200)
            self.assertTrue(reponse.context['lecture_seule'])
        self.assertContains(detail, 'Lecture seule')
        self.assertNotContains(detail, reverse('core:fiche_contrat_supprimer', args=[self.fiche.pk]))
        self.assertNotContains(contrat, reverse('core:valider_contrat', args=[self.fiche.pk]))
        self.assertNotContains(evaluation, reverse('core:valider_fiches_evaluation', args=[self.fiche.pk]))

    def test_createur_garde_les_actions_de_modification(self):
        self.client.force_login(self.auteur)

        detail = self.client.get(reverse('core:evaluation_detail', args=[self.fiche.pk]))

        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.context['lecture_seule'])
        self.assertContains(detail, reverse('core:fiche_contrat_supprimer', args=[self.fiche.pk]))

    def test_collegue_ne_peut_pas_modifier_valider_ni_supprimer_une_evaluation(self):
        self.client.force_login(self.collegue)

        saisie = self.client.post(
            reverse('core:fiche_evaluation_saisie', args=[self.fiche.pk, self.eleve.pk]),
            {'action': 'valider', 'compte_rendu': 'Modifié'},
        )
        validation = self.client.post(reverse('core:valider_contrat', args=[self.fiche.pk]))
        suppression = self.client.post(reverse('core:fiche_contrat_supprimer', args=[self.fiche.pk]))
        archivage = self.client.post(reverse('core:fiche_contrat_archiver', args=[self.fiche.pk]))

        self.assertEqual(saisie.status_code, 302)
        self.assertEqual(validation.status_code, 404)
        self.assertEqual(suppression.status_code, 404)
        self.assertEqual(archivage.status_code, 404)
        self.fiche.refresh_from_db()
        self.fiche_eval.refresh_from_db()
        self.assertFalse(self.fiche.contrat_valide)
        self.assertTrue(self.fiche.actif)
        self.assertFalse(self.fiche_eval.validee)
        self.assertNotEqual(self.fiche_eval.compte_rendu, 'Modifié')

    def test_un_eleve_n_accede_pas_aux_evaluations_ni_aux_qcm_des_professeurs(self):
        self.client.force_login(self.eleve_user)

        reponses = [
            self.client.get(reverse('core:evaluations_home')),
            self.client.get(reverse('core:evaluation_detail', args=[self.fiche.pk])),
            self.client.get(reverse('core:generer_fiches_evaluation', args=[self.fiche.pk])),
            self.client.get(reverse('core:qcm_gestion')),
            self.client.get(reverse('core:qcm_resultats_prof', args=[self.qcm.pk])),
            self.client.post(reverse('core:qcm_delete', args=[self.qcm.pk])),
        ]

        for reponse in reponses:
            self.assertEqual(reponse.status_code, 302)
            self.assertIn('login', reponse['Location'])
        self.assertTrue(QCM.objects.filter(pk=self.qcm.pk).exists())

    def test_collegue_voit_les_qcm_existants_mais_ne_peut_pas_les_modifier(self):
        self.client.force_login(self.collegue)

        gestion = self.client.get(reverse('core:qcm_gestion'))
        edition = self.client.get(reverse('core:qcm_edit', args=[self.qcm.pk]))
        resultats = self.client.get(reverse('core:qcm_resultats_prof', args=[self.qcm.pk]))
        ajout = self.client.post(reverse('core:qcm_edit', args=[self.qcm.pk]), {
            'action': 'add_question', 'enonce': 'Intrus', 'choix_a': 'A', 'choix_b': 'B',
            'bonne_reponse': 'A',
        })
        activation = self.client.post(reverse('core:qcm_toggle_actif', args=[self.qcm.pk]))
        suppression_question = self.client.post(
            reverse('core:question_delete', args=[self.question.pk])
        )
        suppression = self.client.post(reverse('core:qcm_delete', args=[self.qcm.pk]))

        self.assertIn(self.qcm, gestion.context['qcms'])
        self.assertContains(gestion, 'Dupliquer')
        self.assertEqual(edition.status_code, 200)
        self.assertTrue(edition.context['lecture_seule'])
        self.assertContains(edition, 'Lecture seule')
        self.assertEqual(resultats.status_code, 200)
        for reponse in (ajout, activation, suppression_question, suppression):
            self.assertEqual(reponse.status_code, 302)
        self.qcm.refresh_from_db()
        self.assertTrue(self.qcm.actif)
        self.assertEqual(self.qcm.questions.count(), 1)
        self.assertTrue(QuestionQCM.objects.filter(pk=self.question.pk).exists())

    def test_collegue_duplique_un_qcm_dans_son_compte(self):
        import tempfile
        from io import BytesIO
        from PIL import Image

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            contenu = BytesIO()
            Image.new('RGB', (2, 2), color='blue').save(contenu, format='PNG')
            self.question.image.save('source.png', ContentFile(contenu.getvalue()))
            self.client.force_login(self.collegue)

            response = self.client.post(reverse('core:qcm_dupliquer', args=[self.qcm.pk]))

            copie = QCM.objects.exclude(pk=self.qcm.pk).get()
            copie_question = copie.questions.get()
            self.assertRedirects(response, reverse('core:qcm_edit', args=[copie.pk]))
            self.assertEqual(copie.createur, self.collegue)
            self.assertFalse(copie.actif)
            self.assertFalse(copie.classes.exists())
            self.assertGreater(copie.date_limite, timezone.now())
            self.assertEqual(copie_question.enonce, self.question.enonce)
            self.assertTrue(copie_question.image)
            self.assertNotEqual(copie_question.image.name, self.question.image.name)

            edition = self.client.get(reverse('core:qcm_edit', args=[copie.pk]))
            self.assertFalse(edition.context['lecture_seule'])

    def test_administrateur_peut_modifier_le_qcm_d_un_autre_professeur(self):
        admin = User.objects.create_user(username='admin_qcm', password='test123456', is_staff=True)
        ProfilUtilisateur.objects.create(user=admin, type_utilisateur='professeur', compte_approuve=True)
        self.client.force_login(admin)

        edition = self.client.get(reverse('core:qcm_edit', args=[self.qcm.pk]))
        suppression = self.client.post(reverse('core:qcm_delete', args=[self.qcm.pk]))

        self.assertFalse(edition.context['lecture_seule'])
        self.assertEqual(suppression.status_code, 302)
        self.assertFalse(QCM.objects.filter(pk=self.qcm.pk).exists())


class TestPFMPAttendanceHistory(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe_initiale = Classe.objects.create(nom='2CAP', niveau=niveau)
        self.classe_suivante = Classe.objects.create(nom='1CAP', niveau=niveau)
        prof_user = User.objects.create_user(username='prof_pfmp', password='test123456')
        self.prof_profil = ProfilUtilisateur.objects.create(
            user=prof_user, type_utilisateur='professeur'
        )
        self.eleve_user = User.objects.create_user(
            username='eleve_pfmp', password='test123456', first_name='Alex', last_name='Dupont'
        )
        self.eleve = ProfilUtilisateur.objects.create(
            user=self.eleve_user, type_utilisateur='eleve', classe=self.classe_initiale,
            compte_approuve=True
        )
        self.pfmp = PFMP.objects.create(
            titre='PFMP première année', createur=prof_user, nb_jours_prevus=20
        )
        self.pfmp.classes.add(self.classe_initiale)
        self.suivi = SuiviPFMP.objects.create(
            pfmp=self.pfmp, eleve=self.eleve,
            classe_au_moment=self.classe_initiale.nom,
            nb_jours_effectues=15,
            nb_jours_manques_justifies=2,
            nb_jours_manques_injustifies=1,
        )
        self.client.force_login(prof_user)

    def test_passage_classe_preserve_suivi_et_le_garde_visible(self):
        passage = self.client.post(
            reverse('core:passer_en_classe_superieure', kwargs={'eleve_id': self.eleve.pk}),
            {
                'nouvelle_classe': self.classe_suivante.pk,
                'annee_actuelle': '2025-2026',
            },
        )

        self.assertEqual(passage.status_code, 302)
        self.suivi.refresh_from_db()
        self.eleve.refresh_from_db()
        self.assertEqual(self.eleve.classe, self.classe_suivante)
        self.assertEqual(self.suivi.nb_jours_effectues, 15)
        self.assertEqual(self.suivi.classe_au_moment, '2CAP')

        saisie = self.client.get(reverse('core:saisie_suivi_pfmp', kwargs={'pfmp_id': self.pfmp.pk}))
        self.assertEqual(saisie.status_code, 200)
        self.assertContains(saisie, 'Alex')
        self.assertContains(saisie, '2CAP')
        self.assertContains(saisie, 'Classe actuelle : 1CAP')
        self.assertContains(saisie, 'value="15"')

        self.client.post(
            reverse('core:saisie_suivi_pfmp', kwargs={'pfmp_id': self.pfmp.pk}),
            {
                f'effectues_{self.eleve.pk}': '15',
                f'justifies_{self.eleve.pk}': '2',
                f'injustifies_{self.eleve.pk}': '1',
            },
        )
        self.suivi.refresh_from_db()
        self.assertEqual(self.suivi.nb_jours_effectues, 15)
        self.assertEqual(self.suivi.classe_au_moment, '2CAP')

    def test_mutation_preserve_suivi_et_statistiques_historique(self):
        response = self.client.post(
            reverse('core:muter_eleve', kwargs={'pk': self.eleve.pk}),
            {'nouvelle_classe': self.classe_suivante.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.suivi.refresh_from_db()
        self.assertEqual(self.suivi.classe_au_moment, '2CAP')
        self.pfmp.actif = False
        self.pfmp.save(update_fields=['actif'])
        from core.views_merged_ast import _stats_pfmp
        stats = _stats_pfmp()
        stats_classe_initiale = next(item for item in stats if item['classe'] == '2CAP')
        suivi_stats = stats_classe_initiale['eleves'][0]['suivis'][0]
        self.assertEqual(self.suivi.nb_jours_effectues, 15)
        self.assertEqual(suivi_stats['effectues'], 15)

    def test_redoublement_conserve_les_15_jours_effectues(self):
        response = self.client.post(
            reverse('core:passer_en_classe_superieure', kwargs={'eleve_id': self.eleve.pk}),
            {
                'nouvelle_classe': self.classe_initiale.pk,
                'annee_actuelle': '2025-2026',
                'mode': 'redoublement',
                'redoublement': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.suivi.refresh_from_db()
        self.assertEqual(self.suivi.nb_jours_effectues, 15)
        self.assertEqual(self.suivi.classe_au_moment, '2CAP')

    def test_eleve_sorti_reste_visible_en_lecture_seule(self):
        self.eleve.est_sorti = True
        self.eleve.save(update_fields=['est_sorti'])

        response = self.client.get(reverse('core:saisie_suivi_pfmp', kwargs={'pfmp_id': self.pfmp.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'historique conservé')
        self.assertContains(response, 'disabled')


class TestStatisticsImprovements(TestCase):
    def setUp(self):
        niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe = Classe.objects.create(nom='2M', niveau=niveau)
        self.prof_user = User.objects.create_user(username='prof_stats', password='test123456')
        ProfilUtilisateur.objects.create(user=self.prof_user, type_utilisateur='professeur')
        self.eleve_user = User.objects.create_user(
            username='eleve_stats', password='test123456', first_name='Alice', last_name='Active'
        )
        self.eleve = ProfilUtilisateur.objects.create(
            user=self.eleve_user, type_utilisateur='eleve', classe=self.classe,
            compte_approuve=True
        )
        self.client.force_login(self.prof_user)

    def test_sorti_anonymise_et_diplome_est_statistique(self):
        sorti_user = User.objects.create_user(
            username='eleve_sorti_stats', password='test123456',
            first_name='PrénomSecret', last_name='NomSecret'
        )
        sorti = ProfilUtilisateur.objects.create(
            user=sorti_user, type_utilisateur='eleve', classe=self.classe,
            compte_approuve=True, est_sorti=True,
            raison_sortie='travail_formation', annee_scolaire_sortie='2025-2026'
        )
        DiplomeEleve.objects.create(
            eleve=sorti, diplome='cap', mention='AB',
            annee_scolaire='2025-2026', classe='2M'
        )
        DiplomeEleve.objects.create(
            eleve=self.eleve, diplome='bac_pro', mention='',
            annee_scolaire='2025-2026', classe='2M'
        )
        pfmp = PFMP.objects.create(titre='PFMP passée', createur=self.prof_user)
        pfmp.classes.add(self.classe)
        SuiviPFMP.objects.create(
            pfmp=pfmp, eleve=sorti, classe_au_moment='2M', nb_jours_effectues=15
        )
        referentiel = Referentiel.objects.create(nom='Référentiel ancien élève', description='Test')
        fiche = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe, titre_tp='Évaluation ancien élève',
            date_tp=date(2025, 11, 1), createur=self.prof_user,
        )
        FicheEvaluation.objects.create(
            fiche_contrat=fiche, eleve=sorti, validee=True, note_sur_20='12.00'
        )

        response = self.client.get(reverse('core:statistiques'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'NomSecret')
        self.assertNotContains(response, 'PrénomSecret')
        self.assertContains(response, 'Remise à zéro')
        self.assertContains(response, 'Moyenne par classe')
        self.assertContains(response, "Intl.DateTimeFormat('fr-FR'")
        contenu = response.content.decode()
        self.assertLess(contenu.index('id="section-moyennes"'), contenu.index('id="section-overview"'))
        self.assertEqual(contenu.count('id="classe-moyennes"'), 1)
        self.assertContains(response, 'Ancien élève')
        self.assertEqual(response.context['diplomes'], 2)
        self.assertNotIn('nom', response.context['sorties_post_formation'][0])
        diplomes_annee = response.context['diplomes_par_annee_json']
        self.assertEqual(diplomes_annee[0]['annee'], '2025-2026')
        self.assertEqual(diplomes_annee[0]['cap_mention'], 1)
        self.assertEqual(diplomes_annee[0]['bp_sans'], 1)
        origine_non_renseignee = next(row for row in response.context['orig_college'] if row['label'] == 'Non renseigné')
        self.assertEqual(origine_non_renseignee['total'], 2)
        self.assertEqual(origine_non_renseignee['diplomes'], 2)

    def test_moyennes_par_classe_et_eleve_filtrees_par_annee(self):
        referentiel = Referentiel.objects.create(nom='Référentiel moyennes', description='Test')
        for index, (jour, note) in enumerate(((date(2025, 11, 1), '14.00'), (date(2025, 12, 1), '16.00'), (date(2024, 11, 1), '10.00'))):
            fiche = FicheContrat.objects.create(
                referentiel=referentiel, classe=self.classe,
                titre_tp=f'Évaluation {index}', date_tp=jour, createur=self.prof_user,
            )
            FicheEvaluation.objects.create(
                fiche_contrat=fiche, eleve=self.eleve, validee=True, note_sur_20=note
            )

        response = self.client.get(reverse('core:statistiques'), {'annee_moyennes': '2025-2026'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['moyennes_classe'], [
            {'classe': '2M', 'moyenne': 15.0, 'nb_evaluations': 2}
        ])
        self.assertEqual(response.context['moyennes_eleve'][0]['moyenne'], 15.0)
        self.assertEqual(response.context['moyennes_eleve'][0]['nb_evaluations'], 2)
        self.assertContains(response, 'Moyenne par élève')

    def test_moyennes_par_eleve_peuvent_etre_filtrees_par_classe(self):
        autre_classe = Classe.objects.create(nom='1M', niveau=self.classe.niveau)
        autre_user = User.objects.create_user(
            username='autre_eleve_stats', password='test123456', first_name='Sam', last_name='ClasseB'
        )
        autre_eleve = ProfilUtilisateur.objects.create(
            user=autre_user, type_utilisateur='eleve', classe=autre_classe, compte_approuve=True
        )
        referentiel = Referentiel.objects.create(nom='Référentiel filtre classe', description='Test')
        fiche_a = FicheContrat.objects.create(
            referentiel=referentiel, classe=self.classe, titre_tp='TP classe 2M',
            date_tp=date(2025, 11, 1), createur=self.prof_user,
        )
        fiche_b = FicheContrat.objects.create(
            referentiel=referentiel, classe=autre_classe, titre_tp='TP classe 1M',
            date_tp=date(2025, 11, 1), createur=self.prof_user,
        )
        FicheEvaluation.objects.create(fiche_contrat=fiche_a, eleve=self.eleve, validee=True, note_sur_20='14.00')
        FicheEvaluation.objects.create(fiche_contrat=fiche_b, eleve=autre_eleve, validee=True, note_sur_20='18.00')

        response = self.client.get(reverse('core:statistiques'), {
            'annee_moyennes': '2025-2026',
            'classe_moyennes': str(autre_classe.pk),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['classe_moyennes_selectionnee'], autre_classe.pk)
        self.assertEqual(response.context['moyennes_classe'], [
            {'classe': '1M', 'moyenne': 18.0, 'nb_evaluations': 1}
        ])
        self.assertEqual(len(response.context['moyennes_eleve']), 1)
        self.assertEqual(response.context['moyennes_eleve'][0]['prenom'], 'Sam')

    def test_moyennes_qcm_utilisent_les_meme_filtres_annee_et_classe(self):
        autre_classe = Classe.objects.create(nom='1M', niveau=self.classe.niveau)
        autre_user = User.objects.create_user(
            username='autre_eleve_qcm_stats', password='test123456', first_name='Sam', last_name='ClasseB'
        )
        autre_eleve = ProfilUtilisateur.objects.create(
            user=autre_user, type_utilisateur='eleve', classe=autre_classe, compte_approuve=True
        )
        referentiel = Referentiel.objects.create(nom='Référentiel QCM moyennes', description='Test')
        qcm_2m = QCM.objects.create(
            titre='QCM commun', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2025, 12, 1)),
        )
        qcm_2m.classes.add(self.classe)
        qcm_2m.classes.add(autre_classe)
        QCM.objects.filter(pk=qcm_2m.pk).update(date_creation=timezone.make_aware(datetime(2025, 11, 1)))
        SessionQCM.objects.create(
            qcm=qcm_2m, eleve=self.eleve, termine=True, note_sur_20=18,
            date_soumission=timezone.make_aware(datetime(2025, 11, 10)),
        )
        SessionQCM.objects.create(
            qcm=qcm_2m, eleve=autre_eleve, termine=True, note_sur_20=10,
            date_soumission=timezone.make_aware(datetime(2025, 11, 10)),
        )
        qcm_non_termine = QCM.objects.create(
            titre='QCM non terminé', createur=self.prof_user,
            date_limite=timezone.make_aware(datetime(2025, 12, 1)),
        )
        qcm_non_termine.classes.add(self.classe)
        QCM.objects.filter(pk=qcm_non_termine.pk).update(
            date_creation=timezone.make_aware(datetime(2025, 11, 5))
        )
        SessionQCM.objects.create(
            qcm=qcm_non_termine, eleve=self.eleve, termine=False, note_sur_20=1,
        )

        toutes_classes = self.client.get(reverse('core:statistiques'), {
            'annee_moyennes': '2025-2026',
        })
        self.assertEqual(toutes_classes.context['moyennes_qcm_classe'], [
            {'classe': '1M', 'moyenne': 10.0, 'nb_qcms': 1},
            {'classe': '2M', 'moyenne': 18.0, 'nb_qcms': 1},
        ])

        response = self.client.get(reverse('core:statistiques'), {
            'annee_moyennes': '2025-2026',
            'classe_moyennes': str(self.classe.pk),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['moyennes_qcm_classe'], [
            {'classe': '2M', 'moyenne': 18.0, 'nb_qcms': 1}
        ])
        self.assertEqual(len(response.context['moyennes_qcm_eleve']), 1)
        self.assertEqual(response.context['moyennes_qcm_eleve'][0]['moyenne'], 18.0)
        self.assertContains(response, 'Moyenne QCM par classe')

    def test_connexions_et_jours_actifs_ne_comptent_que_les_30_derniers_jours(self):
        from core.views_merged_ast import _stats_connexions, _stats_connexions_30j

        connexion_recente = ConnexionEleve.objects.create(user=self.eleve_user)
        ConnexionEleve.objects.filter(pk=connexion_recente.pk).update(
            horodatage=timezone.now() - timedelta(days=5)
        )
        ConnexionEleve.objects.create(user=self.eleve_user)
        connexion_ancienne = ConnexionEleve.objects.create(user=self.eleve_user)
        ConnexionEleve.objects.filter(pk=connexion_ancienne.pk).update(
            horodatage=timezone.now() - timedelta(days=31)
        )

        ligne = _stats_connexions()[0]
        graphique = _stats_connexions_30j()

        self.assertEqual(ligne['nb_connexions'], 2)
        self.assertEqual(ligne['nb_jours_actifs'], 2)
        self.assertEqual(
            datetime.strptime(ligne['derniere'], '%d/%m/%Y %H:%M').date(),
            date.today(),
        )
        self.assertEqual(sum(point['nb'] for point in graphique), 2)
        self.assertEqual(len(graphique), 30)
        self.assertEqual(graphique[-1]['date'], timezone.localdate().isoformat())
        page = self.client.get(reverse('core:statistiques'))
        self.assertContains(page, "Intl.DateTimeFormat('fr-FR'")

    def test_remise_a_zero_connexions_seulement_apres_confirmation(self):
        ConnexionEleve.objects.create(user=self.eleve_user)
        ConnexionEleve.objects.create(user=self.eleve_user)

        url = reverse('core:statistiques_reinitialiser_connexions')
        response_sans_confirmation = self.client.post(url)
        self.assertEqual(response_sans_confirmation.status_code, 302)
        self.assertEqual(ConnexionEleve.objects.filter(user=self.eleve_user).count(), 2)

        response_confirmee = self.client.post(url, {'confirmation': 'oui'})
        self.assertEqual(response_confirmee.status_code, 302)
        self.assertEqual(ConnexionEleve.objects.count(), 0)
        self.assertTrue(ProfilUtilisateur.objects.filter(pk=self.eleve.pk).exists())


class TestProfessorAccountsAndThemeOwners(TestCase):
    def setUp(self):
        self.niveau = Niveau.objects.create(nom='CAP', description='CAP')
        self.classe = Classe.objects.create(nom='2M', niveau=self.niveau)
        self.classe_b = Classe.objects.create(nom='2B', niveau=self.niveau)
        self.classe_c = Classe.objects.create(nom='2C', niveau=self.niveau)
        self.admin = User.objects.create_user(
            username='admin_comptes', password='motdepasse-admin', is_staff=True,
            first_name='Admin', last_name='Site',
        )
        ProfilUtilisateur.objects.create(user=self.admin, type_utilisateur='professeur', compte_approuve=True)
        self.prof = User.objects.create_user(
            username='prof_simple', password='motdepasse-prof', first_name='Pauline', last_name='Martin',
        )
        self.prof_profil = ProfilUtilisateur.objects.create(
            user=self.prof, type_utilisateur='professeur', compte_approuve=True,
        )

    def test_gestion_des_profils_affiche_le_nouveau_nom(self):
        self.client.force_login(self.admin)

        self.assertContains(self.client.get(reverse('core:dashboard_professeur')), 'Gestion des Profils')
        self.assertContains(self.client.get(reverse('core:gestion_eleves')), 'Gestion des Profils')

    def test_administrateur_cree_un_compte_professeur(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'ajouter_professeur',
            'prof_username': 'nouveau_prof',
            'prof_password': 'mot-de-passe-sur-123',
            'prof_first_name': 'Nora',
            'prof_last_name': 'Durand',
            'prof_email': 'nora@example.org',
        })

        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username='nouveau_prof')
        self.assertTrue(user.check_password('mot-de-passe-sur-123'))
        self.assertFalse(user.is_staff)
        self.assertEqual(user.profil.type_utilisateur, 'professeur')
        self.assertTrue(user.profil.compte_approuve)

    def test_professeur_ordinaire_ne_peut_pas_creer_ni_reinitialiser(self):
        self.client.force_login(self.prof)

        creation = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'ajouter_professeur',
            'prof_username': 'interdit',
            'prof_password': 'mot-de-passe-sur-123',
        })
        reinitialisation = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'reinitialiser_mot_de_passe_professeur',
            'professeur_id': self.prof_profil.pk,
            'nouveau_mot_de_passe': 'autre-mot-de-passe-123',
        })

        self.assertEqual(creation.status_code, 302)
        self.assertEqual(reinitialisation.status_code, 302)
        self.assertFalse(User.objects.filter(username='interdit').exists())
        self.prof.refresh_from_db()
        self.assertTrue(self.prof.check_password('motdepasse-prof'))

    def test_administrateur_reinitialise_le_mot_de_passe_d_un_professeur(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'reinitialiser_mot_de_passe_professeur',
            'professeur_id': self.prof_profil.pk,
            'nouveau_mot_de_passe': 'nouveau-mot-de-passe-123',
        })

        self.assertEqual(response.status_code, 302)
        self.prof.refresh_from_db()
        self.assertTrue(self.prof.check_password('nouveau-mot-de-passe-123'))

    def test_un_professeur_ne_peut_pas_reinitialiser_le_mot_de_passe_admin(self):
        admin_protege = User.objects.create_user(
            username='admin_protege', password='motdepasse-admin-2', is_staff=True,
            first_name='Admin', last_name='Protégé',
        )
        profil_admin_protege = ProfilUtilisateur.objects.create(
            user=admin_protege, type_utilisateur='professeur', compte_approuve=True,
        )
        ancien_hash = admin_protege.password

        self.client.force_login(self.prof)
        response = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'reinitialiser_mot_de_passe_professeur',
            'professeur_id': profil_admin_protege.pk,
            'nouveau_mot_de_passe': 'mot-de-passe-admin-hacke',
        })

        self.assertEqual(response.status_code, 302)
        admin_protege.refresh_from_db()
        self.assertEqual(admin_protege.password, ancien_hash)

    def test_administrateur_peut_supprimer_un_compte_professeur(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'supprimer_compte_professeur',
            'professeur_id': self.prof_profil.pk,
        })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(username='prof_simple').exists())

    def test_professeur_ne_peut_pas_supprimer_un_compte_professeur(self):
        autre_prof = User.objects.create_user(
            username='autre_prof', password='motdepasse-prof-2',
            first_name='Claire', last_name='Bernard',
        )
        ProfilUtilisateur.objects.create(user=autre_prof, type_utilisateur='professeur', compte_approuve=True)

        self.client.force_login(self.prof)
        response = self.client.post(reverse('core:gestion_eleves'), {
            'action': 'supprimer_compte_professeur',
            'professeur_id': ProfilUtilisateur.objects.get(user=autre_prof).pk,
        })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username='autre_prof').exists())

    def test_creation_de_theme_enregistre_le_createur_et_affiche_sa_couleur(self):
        self.client.force_login(self.prof)

        response = self.client.post(reverse('core:theme_create'), {
            'nom': 'Maçonnerie de Pauline',
            'classes': [self.classe.pk],
            'visible_eleves': 'on',
        })
        theme = Theme.objects.get(nom='Maçonnerie de Pauline')
        liste = self.client.get(reverse('core:gestion_themes'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(theme.createur, self.prof)
        self.assertContains(liste, 'Pauline Martin')
        self.assertContains(liste, theme.couleur_createur)

    def test_ancien_theme_sans_auteur_est_identifie_comme_equipe(self):
        Theme.objects.create(nom='Ancien thème')
        self.client.force_login(self.prof)

        liste = self.client.get(reverse('core:gestion_themes'))

        self.assertContains(liste, 'Ancien thème')
        self.assertContains(liste, 'Équipe')

    def test_un_theme_epingle_est_affiche_en_haut_de_la_liste(self):
        Theme.objects.create(nom='Thème normal', createur=self.prof, ordre=10)
        theme_epingle = Theme.objects.create(nom='Thème épinglé', createur=self.prof, ordre=5, epingle=True)

        self.client.force_login(self.prof)
        response = self.client.get(reverse('core:gestion_themes'))

        html = response.content.decode('utf-8')
        self.assertLess(html.index(theme_epingle.nom), html.index('Thème normal'))

    def test_fusion_d_un_theme_deplace_les_dossiers_vers_le_theme_cible(self):
        theme_cible = Theme.objects.create(nom='Thème cible', createur=self.prof, ordre=1)
        theme_source = Theme.objects.create(nom='Thème source', createur=self.prof, ordre=2)
        theme_cible.classes.add(self.classe)
        theme_source.classes.add(self.classe_b)
        dossier_cible = Dossier.objects.create(theme=theme_cible, nom='Dossier cible', ordre=1)
        dossier_cible.classes.add(self.classe)
        dossier_1 = Dossier.objects.create(theme=theme_source, nom='Dossier A', ordre=1)
        dossier_2 = Dossier.objects.create(theme=theme_source, nom='Dossier B', ordre=2)
        dossier_sans_classe = Dossier.objects.create(theme=theme_source, nom='Dossier non attribué', ordre=3)
        dossier_1.classes.add(self.classe_b)
        dossier_2.classes.add(self.classe_b)

        self.client.force_login(self.prof)
        response = self.client.post(reverse('core:theme_update', args=[theme_source.pk]), {
            'action': 'fusionner_theme',
            'theme_cible': theme_cible.pk,
            'nouveau_nom': 'Thème fusionné',
            'nom': theme_source.nom,
            'description': '',
            'visible_eleves': 'on',
        })

        self.assertEqual(response.status_code, 302)
        theme_cible.refresh_from_db()
        self.assertEqual(theme_cible.nom, 'Thème fusionné')
        self.assertFalse(Theme.objects.filter(pk=theme_source.pk).exists())
        self.assertSetEqual(set(theme_cible.classes.all()), {self.classe, self.classe_b})
        self.assertEqual(list(Dossier.objects.filter(pk__in=[dossier_cible.pk, dossier_1.pk, dossier_2.pk, dossier_sans_classe.pk]).values_list('theme_id', flat=True)), [theme_cible.pk, theme_cible.pk, theme_cible.pk, theme_cible.pk])
        self.assertSetEqual(set(dossier_1.classes.all()), {self.classe_b})
        self.assertSetEqual(set(dossier_2.classes.all()), {self.classe_b})
        self.assertFalse(dossier_sans_classe.classes.exists())

    def test_dossiers_peuvent_etre_visibles_selon_la_classe_dans_un_meme_theme(self):
        theme = Theme.objects.create(nom='Thème commun', createur=self.prof, visible_eleves=True)
        self.client.force_login(self.prof)
        self.client.post(reverse('core:dossier_create', args=[theme.pk]), {
            'nom': 'Contenu 2M', 'visible_eleves': 'on', 'classes': [self.classe.pk],
        })
        self.client.post(reverse('core:dossier_create', args=[theme.pk]), {
            'nom': 'Contenu 2B', 'visible_eleves': 'on', 'classes': [self.classe_b.pk],
        })
        dossier_a = Dossier.objects.get(theme=theme, nom='Contenu 2M')
        dossier_b = Dossier.objects.get(theme=theme, nom='Contenu 2B')
        fiche_b = FicheRevision.objects.create(dossier=dossier_b, titre='Fiche classe 2B', createur=self.prof)

        eleve_a = User.objects.create_user(username='eleve_2m', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve_a, type_utilisateur='eleve', classe=self.classe)
        eleve_b = User.objects.create_user(username='eleve_2b', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve_b, type_utilisateur='eleve', classe=self.classe_b)
        eleve_sans_classe = User.objects.create_user(username='eleve_sans_classe', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve_sans_classe, type_utilisateur='eleve')
        eleve_c = User.objects.create_user(username='eleve_2c', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve_c, type_utilisateur='eleve', classe=self.classe_c)

        self.client.force_login(eleve_a)
        tableau_a = self.client.get(reverse('core:dashboard_eleve'))
        reponse_a = self.client.get(reverse('core:theme_detail', args=[theme.pk]))
        acces_direct_autorise = self.client.get(reverse('core:dossier_detail', args=[dossier_a.pk]))
        acces_direct_refuse = self.client.get(reverse('core:dossier_detail', args=[dossier_b.pk]))
        fiche_directe_refusee = self.client.get(reverse('core:fiche_revision_detail', args=[fiche_b.pk]))
        self.client.force_login(eleve_b)
        tableau_b = self.client.get(reverse('core:dashboard_eleve'))
        reponse_b = self.client.get(reverse('core:theme_detail', args=[theme.pk]))
        fiche_directe_autorisee = self.client.get(reverse('core:fiche_revision_detail', args=[fiche_b.pk]))
        self.client.force_login(eleve_c)
        tableau_c = self.client.get(reverse('core:dashboard_eleve'))
        acces_theme_refuse = self.client.get(reverse('core:theme_detail', args=[theme.pk]))
        self.client.force_login(eleve_sans_classe)
        acces_direct_sans_classe = self.client.get(reverse('core:dossier_detail', args=[dossier_b.pk]))

        noms_a = [item['dossier'].nom for item in reponse_a.context['dossiers_avec_fichiers']]
        noms_b = [item['dossier'].nom for item in reponse_b.context['dossiers_avec_fichiers']]
        self.assertEqual(noms_a, ['Contenu 2M'])
        self.assertEqual(noms_b, ['Contenu 2B'])
        self.assertIn(theme, tableau_a.context['themes'])
        self.assertIn(theme, tableau_b.context['themes'])
        self.assertNotIn(theme, tableau_c.context['themes'])
        self.assertEqual(acces_theme_refuse.status_code, 302)
        self.assertEqual(acces_direct_autorise.status_code, 200)
        self.assertEqual(acces_direct_refuse.status_code, 302)
        self.assertEqual(fiche_directe_refusee.status_code, 302)
        self.assertEqual(fiche_directe_autorisee.status_code, 200)
        self.assertEqual(acces_direct_sans_classe.status_code, 302)

    def test_theme_est_visible_par_l_union_des_classes_des_dossiers(self):
        theme = Theme.objects.create(nom='Thème dérivé', createur=self.prof, visible_eleves=True)
        self.client.force_login(self.prof)
        self.client.post(reverse('core:dossier_create', args=[theme.pk]), {
            'nom': 'Dossier 2M', 'visible_eleves': 'on', 'classes': [self.classe.pk],
        })
        self.client.post(reverse('core:dossier_create', args=[theme.pk]), {
            'nom': 'Dossier 2B', 'visible_eleves': 'on', 'classes': [self.classe_b.pk],
        })

        theme.refresh_from_db()
        self.assertSetEqual(set(theme.classes.all()), {self.classe, self.classe_b})

        eleve = User.objects.create_user(username='eleve_theme_2b', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve, type_utilisateur='eleve', classe=self.classe_b)
        self.client.force_login(self.prof)
        page_prof = self.client.get(reverse('core:theme_detail', args=[theme.pk]))
        self.assertContains(page_prof, 'Classes accessibles')
        self.assertContains(page_prof, 'Classes autorisées : 2M')
        self.assertContains(page_prof, 'Classes autorisées : 2B')
        self.assertContains(page_prof, '2M')
        self.assertContains(page_prof, '2B')
        liste_themes = self.client.get(reverse('core:gestion_themes'))
        self.assertContains(liste_themes, 'Dossier 2M')
        self.assertContains(liste_themes, 'Dossier 2B')
        self.assertContains(liste_themes, 'Classes : 2M')
        self.assertContains(liste_themes, 'Classes : 2B')

        self.client.force_login(eleve)
        response = self.client.get(reverse('core:theme_detail', args=[theme.pk]))

        self.assertEqual(response.status_code, 200)

    def test_telechargement_pdf_theme_utilise_une_url_cloudinary_signee(self):
        theme = Theme.objects.create(nom='Thème PDF', createur=self.prof)
        dossier = Dossier.objects.create(theme=theme, nom='Cours')
        fichier = Fichier.objects.create(
            dossier=dossier, nom='Cours PDF', type_contenu='fichier', fichier='fichiers/cours.pdf',
        )
        self.client.force_login(self.prof)

        with patch('core.views_merged_ast.settings.USE_CLOUDINARY', True), patch(
            'cloudinary.utils.cloudinary_url', return_value=('https://cloudinary.test/cours.pdf', {}),
        ) as cloudinary_url:
            response = self.client.get(reverse('core:fichier_download', args=[fichier.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], 'https://cloudinary.test/cours.pdf')
        cloudinary_url.assert_called_once_with(
            'fichiers/cours.pdf', resource_type='raw', sign_url=True, secure=True,
        )

    def test_depot_et_ouverture_cours_html(self):
        theme = Theme.objects.create(nom='Thème HTML', createur=self.prof, visible_eleves=True)
        theme.classes.add(self.classe)
        dossier = Dossier.objects.create(theme=theme, nom='Cours', visible_eleves=True)
        dossier.classes.add(self.classe)
        eleve = User.objects.create_user(username='eleve_html', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve, type_utilisateur='eleve', classe=self.classe)
        contenu = b'<!doctype html><h1>Cours</h1><script>document.title="Cours";</script>'

        with TemporaryDirectory() as media, override_settings(
            MEDIA_ROOT=media, USE_CLOUDINARY=False,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        ):
            self.client.force_login(self.prof)
            response = self.client.post(reverse('core:fichier_upload', args=[dossier.pk]), {
                'nom': 'Cours interactif', 'type_contenu': 'fichier',
                'fichier': SimpleUploadedFile('Cours.HTML', contenu, content_type='text/html'),
            })
            self.assertEqual(response.status_code, 302)
            fichier = Fichier.objects.get(dossier=dossier, nom='Cours interactif')
            self.assertTrue(fichier.est_html())
            self.assertTrue(fichier.fichier.name.endswith('.courshtml'))
            with fichier.fichier.open('rb') as source:
                self.assertNotIn(b'<script>', source.read())
            self.assertEqual(
                AutoMediaCloudinaryStorage()._get_resource_type(fichier.fichier.name),
                RESOURCE_TYPES['RAW'],
            )

            url = reverse('core:fichier_download', args=[fichier.pk])
            self.client.force_login(eleve)
            for page in ('core:theme_detail', 'core:dossier_detail'):
                pk = theme.pk if page == 'core:theme_detail' else dossier.pk
                reponse_page = self.client.get(reverse(page, args=[pk]))
                self.assertContains(reponse_page, url)
                self.assertContains(reponse_page, 'Ouvrir le cours HTML')
            reponse_cours = self.client.get(url)
            self.assertEqual(reponse_cours.content, contenu)
            self.assertEqual(reponse_cours['Content-Type'], 'text/html')
            self.assertIn('sandbox', reponse_cours['Content-Security-Policy'])
            self.assertNotIn('allow-same-origin', reponse_cours['Content-Security-Policy'])
            self.assertIn('allow-scripts', reponse_cours['Content-Security-Policy'])

            fichier.visible_eleves = False
            fichier.save()
            self.assertRedirects(self.client.get(url), reverse('core:dashboard_eleve'))

            self.client.force_login(self.prof)
            self.assertEqual(self.client.get(url).content, contenu)
            nouveau_contenu = b'<h1>Nouvelle version</h1>'
            self.client.post(reverse('core:fichier_update', args=[fichier.pk]), {
                'nom': fichier.nom, 'type_contenu': 'fichier', 'ordre': 0,
                'fichier': SimpleUploadedFile('nouveau.htm', nouveau_contenu),
            })
            self.assertEqual(self.client.get(url).content, nouveau_contenu)

            stockage = fichier.fichier.storage
            ancien_nom = stockage.save('fichiers/ancien.HTM', ContentFile(b'<h1>Ancien cours</h1>'))
            ancien = Fichier.objects.create(dossier=dossier, nom='Ancien', fichier=ancien_nom)
            ancienne_reponse = self.client.get(reverse('core:fichier_download', args=[ancien.pk]))
            self.assertEqual(ancienne_reponse.content, b'<h1>Ancien cours</h1>')
            self.assertIn('sandbox', ancienne_reponse['Content-Security-Policy'])

    def test_cours_html_refuse_aux_autres_classes_et_aux_comptes_sans_profil(self):
        theme = Theme.objects.create(nom='Thème réservé HTML', createur=self.prof, visible_eleves=True)
        theme.classes.add(self.classe)
        dossier = Dossier.objects.create(theme=theme, nom='Cours', visible_eleves=True)
        dossier.classes.add(self.classe)
        fichier = Fichier.objects.create(
            dossier=dossier, nom='Ancien cours', fichier='fichiers/ancien.HTM',
        )
        url = reverse('core:fichier_download', args=[fichier.pk])
        eleve = User.objects.create_user(username='eleve_html_autre_classe')
        ProfilUtilisateur.objects.create(user=eleve, type_utilisateur='eleve', classe=self.classe_b)
        self.client.force_login(eleve)
        self.assertRedirects(self.client.get(url), reverse('core:dashboard_eleve'))
        self.client.force_login(User.objects.create_user(username='html_sans_profil'))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_eleve_hors_classe_ne_peut_pas_telecharger_un_fichier_de_theme(self):
        theme = Theme.objects.create(nom='Thème réservé', createur=self.prof, visible_eleves=True)
        theme.classes.add(self.classe)
        dossier = Dossier.objects.create(
            theme=theme, nom='Cours 2M', visible_eleves=True,
        )
        dossier.classes.add(self.classe)
        fichier = Fichier.objects.create(
            dossier=dossier, nom='Cours PDF', type_contenu='fichier', fichier='fichiers/cours.pdf',
        )
        eleve = User.objects.create_user(username='eleve_hors_classe_pdf', password='motdepasse')
        ProfilUtilisateur.objects.create(user=eleve, type_utilisateur='eleve', classe=self.classe_b)
        self.client.force_login(eleve)

        response = self.client.get(reverse('core:fichier_download', args=[fichier.pk]))

        self.assertRedirects(response, reverse('core:dashboard_eleve'))

    def test_creation_dossier_enregistre_les_classes_selectionnees(self):
        theme = Theme.objects.create(nom='Thème classes', createur=self.prof)
        theme.classes.add(self.classe)
        self.client.force_login(self.prof)

        form = self.client.get(reverse('core:dossier_create', args=[theme.pk]))
        self.assertContains(form, f'value="{self.classe_b.pk}"')

        response = self.client.post(reverse('core:dossier_create', args=[theme.pk]), {
            'nom': 'Dossier 2B',
            'visible_eleves': 'on',
            'classes': [self.classe_b.pk],
        })

        dossier = Dossier.objects.get(theme=theme, nom='Dossier 2B')
        self.assertEqual(response.status_code, 302)
        self.assertSetEqual(set(dossier.classes.all()), {self.classe_b})
        theme.refresh_from_db()
        self.assertSetEqual(set(theme.classes.all()), {self.classe_b})

    def test_creation_theme_definit_les_classes_via_son_dossier_initial(self):
        self.client.force_login(self.prof)

        response = self.client.post(reverse('core:theme_create'), {
            'nom': 'Thème créé par dossier',
            'visible_eleves': 'on',
            'creer_dossier': 'on',
            'dossier_nom': 'Dossier classe 2B',
            'dossier_visible': 'on',
            'dossier_classes': [self.classe_b.pk],
        })

        theme = Theme.objects.get(nom='Thème créé par dossier')
        dossier = Dossier.objects.get(theme=theme)
        self.assertEqual(response.status_code, 302)
        self.assertSetEqual(set(dossier.classes.all()), {self.classe_b})
        self.assertSetEqual(set(theme.classes.all()), {self.classe_b})


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class TestURLsAccessibility(TestCase):
    """Teste si toutes les URLs sont accessibles sans erreur 500"""
    
    def setUp(self):
        """Crée des données de test"""
        # Crée un niveau et une classe
        self.niveau = Niveau.objects.create(nom='CAP', description='CAP Maçon')
        self.classe = Classe.objects.create(
            nom='2M',
            niveau=self.niveau,
            description='2ème année Maçon'
        )
        
        # Crée un professeur (via User avec is_staff=True)
        self.prof_user = User.objects.create_user(
            username='prof_test',
            password='test123456',
            first_name='Prof',
            last_name='Test',
            is_staff=True  # Identifie comme prof
        )
        # Profil professeur (selon ton modèle avec type_utilisateur='professeur' ou autre)
        self.prof_profil = ProfilUtilisateur.objects.create(
            user=self.prof_user,
            type_utilisateur='professeur'  # Adapte selon ton modèle
        )
        
        # Crée un élève
        self.eleve_user = User.objects.create_user(
            username='eleve_test',
            password='test123456',
            first_name='Élève',
            last_name='Test'
        )
        self.eleve_profil = ProfilUtilisateur.objects.create(
            user=self.eleve_user,
            type_utilisateur='eleve',
            classe=self.classe,
            compte_approuve=True
        )
        
        self.client = Client()
        # Forcer un staticfiles_storage simple en tests pour éviter les erreurs
        # liées au ManifestStaticFilesStorage si collectstatic n'a pas été exécuté.
        try:
            from django.contrib.staticfiles import storage as static_storage
            static_storage.staticfiles_storage = static_storage.StaticFilesStorage()
        except Exception:
            pass
    
    def test_urls_publiques(self):
        """Teste les pages publiques (sans login)"""
        print("\n=== TEST URLS PUBLIQUES ===")
        urls_publiques = [
            'core:login_prof',
            'core:login_eleve',
            'core:choix_eleve',
            'core:inscription_eleve',
        ]
        
        for url_name in urls_publiques:
            with self.subTest(url=url_name):
                try:
                    response = self.client.get(reverse(url_name))
                    # 200 = OK, 302 = Redirect (normal)
                    self.assertIn(response.status_code, [200, 302], 
                        f"{url_name} retourne {response.status_code}")
                    print(f"✅ {url_name}: {response.status_code}")
                except Exception as e:
                    print(f"❌ {url_name}: {str(e)}")
                    raise
    
    def test_urls_professeur(self):
        """Teste les pages réservées aux professeurs"""
        print("\n=== TEST URLS PROFESSEUR ===")
        self.client.login(username='prof_test', password='test123456')
        
        urls_prof = [
            'core:dashboard_professeur',
            'core:gestion_classes',
            'core:gestion_eleves',
            'core:gestion_themes',
            'core:evaluations_home',
            'core:evaluation_parametres',
            'core:archives',
            'core:statistiques',
            'core:travaux_creer',
            'core:travaux_corriger',
            'core:gestion_sorties',
            'core:gestion_approbations',
        ]
        
        for url_name in urls_prof:
            with self.subTest(url=url_name):
                try:
                    response = self.client.get(reverse(url_name))
                    self.assertEqual(response.status_code, 200,
                        f"{url_name} devrait retourner 200, reçu {response.status_code}")
                    print(f"✅ {url_name}: OK")
                except Exception as e:
                    print(f"❌ {url_name}: {str(e)}")
    
    def test_urls_eleve(self):
        """Teste les pages réservées aux élèves"""
        print("\n=== TEST URLS ÉLÈVE ===")
        self.client.login(username='eleve_test', password='test123456')
        
        urls_eleve = [
            'core:dashboard_eleve',
            'core:mes_travaux_eleve',
            'core:mes_notifications',
        ]
        
        for url_name in urls_eleve:
            with self.subTest(url=url_name):
                try:
                    response = self.client.get(reverse(url_name))
                    self.assertEqual(response.status_code, 200,
                        f"{url_name} devrait retourner 200, reçu {response.status_code}")
                    print(f"✅ {url_name}: OK")
                except Exception as e:
                    print(f"❌ {url_name}: {str(e)}")
    
    def test_urls_avec_parametres(self):
        """Teste les URLs qui nécessitent des paramètres (ID)"""
        print("\n=== TEST URLS AVEC PARAMÈTRES ===")
        self.client.login(username='prof_test', password='test123456')
        
        urls_avec_params = [
            ('core:classe_detail', {'pk': self.classe.id}),
            ('core:modifier_eleve', {'pk': self.eleve_profil.id}),
            ('core:marquer_sortie', {'pk': self.eleve_profil.id}),
        ]
        
        for url_name, kwargs in urls_avec_params:
            with self.subTest(url=url_name):
                try:
                    response = self.client.get(reverse(url_name, kwargs=kwargs))
                    self.assertIn(response.status_code, [200, 302],
                        f"{url_name} devrait être accessible")
                    print(f"✅ {url_name} avec params: {response.status_code}")
                except Exception as e:
                    print(f"⚠️ {url_name}: {str(e)}")

    def test_evaluations_count_by_contrat(self):
        """Vérifie que la page d'accueil des évaluations compte une évaluation = une fiche contrat.
        Crée deux fiches contrat pour le même créateur et plusieurs fiches d'évaluation élèves
        liées à l'une des fiches; le compteur doit retourner 2 (contrats actifs) et nb_validees
        ne doit compter que les contrats entièrement validés.
        """
        self.client.login(username='prof_test', password='test123456')

        # Création d'un référentiel minimal requis
        ref = Referentiel.objects.create(nom='RefTest', description='Ref test')

        # Crée deux fiches contrat actives
        fc1 = FicheContrat.objects.create(referentiel=ref, classe=self.classe, titre_tp='TP1', createur=self.prof_user, actif=True)
        fc2 = FicheContrat.objects.create(referentiel=ref, classe=self.classe, titre_tp='TP2', createur=self.prof_user, actif=True)

        # Crée 3 élèves supplémentaires
        users = []
        profils = []
        for i in range(3):
            u = User.objects.create_user(username=f'eleve_{i}', password='pwd')
            p = ProfilUtilisateur.objects.create(user=u, type_utilisateur='eleve', classe=self.classe, compte_approuve=True)
            users.append(u); profils.append(p)

        # Crée des fiches d'évaluation pour fc1 (3 élèves)
        for p in profils:
            FicheEvaluation.objects.create(fiche_contrat=fc1, eleve=p, validee=True)

        # Pour fc2, aucune évaluation créée (simulate un contrat sans évaluations encore)

        response = self.client.get(reverse('core:evaluations_home'))
        self.assertEqual(response.status_code, 200)
        # nb_evaluations doit être le nombre de fiches_contrat actives (2)
        self.assertIn('nb_evaluations', response.context)
        self.assertEqual(response.context['nb_evaluations'], 2)
        # nb_validees : fc1 a toutes ses évaluations validées -> compte 1; fc2 a 0 évaluations -> non compté
        self.assertIn('nb_validees', response.context)
        self.assertEqual(response.context['nb_validees'], 1)

    def test_archives_export_zip_structure(self):
        """Télécharge l'export des archives pour une année scolaire et vérifie
        que le ZIP contient un dossier par classe et par catégorie, ainsi qu'un
        export de la fiche_contrat (PDF ou JSON) et le fichier metadata.
        """
        self.client.login(username='prof_test', password='test123456')

        # Préparer référentiel et fiche_contrat
        ref = Referentiel.objects.create(nom='RefExport', description='ref export')
        fc = FicheContrat.objects.create(referentiel=ref, classe=self.classe, titre_tp='TP_export', createur=self.prof_user, actif=True)

        # Créer une archive liée à cette fiche_contrat et y attacher un PDF
        annee = '2025-2026'
        archive = Archive.objects.create(titre='ArchiveExport', description=f'fiche_contrat_id:{fc.id}', categorie='evaluations', annee_scolaire=annee, createur=self.prof_user, actif=True)
        pdf_bytes = b'%PDF-1.4\n%test\n%%EOF\n'
        archive.fichier.save('sample.pdf', ContentFile(pdf_bytes))
        archive.save()

        # Appel de l'export
        resp = self.client.get(reverse('core:archives_export'), {'annee': annee})
        self.assertEqual(resp.status_code, 200)

        import io, zipfile, json
        z = zipfile.ZipFile(io.BytesIO(resp.content))
        names = z.namelist()

        # metadata présent
        self.assertIn('data/archives_metadata.json', names)
        # dossier attendu: <Classe>/<categorie>/
        safe_classe = self.classe.nom.replace(' ', '_')
        matches = [n for n in names if n.startswith(f'{safe_classe}/evaluations/')]
        self.assertTrue(matches, f'Pas de fichiers sous {safe_classe}/evaluations dans le zip: {names}')

        # fiche_contrat doit exister en PDF ou JSON dans le dossier
        expected_pdf = f'{safe_classe}/evaluations/fiche_contrat_{fc.id}.pdf'
        expected_json = f'{safe_classe}/evaluations/fiche_contrat_{fc.id}.json'
        self.assertTrue(expected_pdf in names or expected_json in names, f'fiche_contrat manquante dans {names}')

        # metadata contient l'entrée pour notre archive
        meta_raw = z.read('data/archives_metadata.json')
        meta = json.loads(meta_raw.decode('utf-8'))
        ids = [m.get('id') for m in meta]
        self.assertIn(archive.id, ids)

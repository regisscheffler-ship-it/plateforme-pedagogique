from django import forms
from django.core.validators import URLValidator
from django.utils import timezone
from urllib.parse import urlsplit
import re
from .models import ProfilUtilisateur, Theme, PFMP, Portfolio, DossierLISAC, LienLISAC, LienArchiveNuage, CasierNuage  # <-- J'ai ajouté PFMP ici


class PortfolioLienForm(forms.ModelForm):
    lien_externe = forms.URLField(
        label='Lien du portfolio',
        required=False,
        max_length=2048,
        validators=[URLValidator(schemes=['http', 'https'])],
        widget=forms.URLInput(attrs={
            'class': 'form-control',
            'placeholder': 'https://...',
        }),
    )

    class Meta:
        model = Portfolio
        fields = ['lien_externe', 'date_creation_lien']
        widgets = {
            'date_creation_lien': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'}),
        }

    def clean_date_creation_lien(self):
        if 'date_creation_lien' not in self.data:
            return self.initial.get('date_creation_lien')
        date_creation = self.cleaned_data.get('date_creation_lien')
        if date_creation and date_creation > timezone.localdate():
            raise forms.ValidationError("La date de création ne peut pas être dans le futur.")
        return date_creation

    def clean(self):
        cleaned_data = super().clean()
        if 'lien_externe' not in cleaned_data or 'date_creation_lien' not in cleaned_data:
            return cleaned_data
        lien = cleaned_data['lien_externe']
        date_creation = cleaned_data['date_creation_lien']
        if not lien:
            if date_creation and not self.initial.get('lien_externe'):
                self.add_error('date_creation_lien', "Ajoutez d'abord un lien.")
            else:
                cleaned_data['date_creation_lien'] = None
        elif not date_creation and not self.initial.get('lien_externe'):
            cleaned_data['date_creation_lien'] = timezone.localdate()
        return cleaned_data


class CasierNuageForm(forms.ModelForm):
    class Meta:
        model = CasierNuage
        fields = ['lien_depot', 'lien_dossier']
        widgets = {
            'lien_depot': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://nuage...'}),
            'lien_dossier': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://nuage...'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        for field in ('lien_depot', 'lien_dossier'):
            value = cleaned_data.get(field)
            if value:
                url = urlsplit(value)
                hostname = url.hostname or ''
                if (url.scheme != 'https' or not re.fullmatch(r'nuage\d*\.apps\.education\.fr', hostname)
                        or url.netloc.lower() not in (hostname, f'{hostname}:443')):
                    self.add_error(field, 'Indiquez une adresse HTTPS Nuage Apps Éducation valide.')
        return cleaned_data


class LienArchiveNuageForm(forms.ModelForm):
    url = forms.URLField(
        label='Lien Nuage',
        max_length=2048,
        validators=[URLValidator(schemes=['http', 'https'])],
        widget=forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://...'}),
    )

    class Meta:
        model = LienArchiveNuage
        fields = ['titre', 'categorie', 'url', 'date_creation_lien', 'annee_promotion']
        widgets = {
            'titre': forms.TextInput(attrs={'class': 'form-control'}),
            'categorie': forms.Select(attrs={'class': 'form-control'}),
            'date_creation_lien': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'}),
            'annee_promotion': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '2026'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['annee_promotion'].required = True

    def clean_date_creation_lien(self):
        date_creation = self.cleaned_data.get('date_creation_lien')
        if date_creation and date_creation > timezone.localdate():
            raise forms.ValidationError("La date de création ne peut pas être dans le futur.")
        if date_creation:
            return date_creation
        if self.instance.pk:
            return self.instance.date_creation_lien
        return timezone.localdate()


class DossierLISACForm(forms.ModelForm):
    class Meta:
        model = DossierLISAC
        fields = ['nom']
        widgets = {
            'nom': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nom du dossier'}),
        }


class LienLISACForm(forms.ModelForm):
    url = forms.URLField(
        label='Adresse du lien',
        max_length=2048,
        validators=[URLValidator(schemes=['http', 'https'])],
        widget=forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://...'}),
    )
    date_creation_lien = forms.DateField(
        label='Date de création du lien',
        required=False,
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'}),
    )

    class Meta:
        model = LienLISAC
        fields = ['nom', 'url', 'date_creation_lien']
        widgets = {'nom': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nom du lien'})}

    def clean_date_creation_lien(self):
        date_creation = self.cleaned_data.get('date_creation_lien')
        if date_creation and date_creation > timezone.localdate():
            raise forms.ValidationError("La date de création ne peut pas être dans le futur.")
        return date_creation or self.instance.date_creation_lien or timezone.localdate()


class FormulaireSortie(forms.ModelForm):
    """
    Formulaire pour marquer un élève comme sorti
    avec gestion dynamique du diplôme
    """
    class Meta:
        model = ProfilUtilisateur
        fields = [
            'date_sortie',
            'annee_scolaire_sortie',
            'raison_sortie',
            'type_diplome_obtenu',
            'mention_obtenue',
            'poursuite_etudes',
            'type_poursuite'
        ]
        widgets = {
            'date_sortie': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
                'required': True
            }),
            'annee_scolaire_sortie': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ex: 2024-2025',
                'required': True
            }),
            'raison_sortie': forms.Select(attrs={
                'class': 'form-control',
                'id': 'raison_sortie',
                'required': True
            }),
            'type_diplome_obtenu': forms.Select(attrs={
                'class': 'form-control',
            }),
            'mention_obtenue': forms.Select(attrs={
                'class': 'form-control',
            }),
            'poursuite_etudes': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
                'id': 'poursuite_etudes'
            }),
            'type_poursuite': forms.Select(attrs={
                'class': 'form-control',
                'id': 'type_poursuite'
            }),
        }
        labels = {
            'date_sortie': 'Date de sortie *',
            'annee_scolaire_sortie': 'Année scolaire *',
            'raison_sortie': 'Raison de la sortie *',
            'type_diplome_obtenu': 'Type de diplôme',
            'mention_obtenue': 'Mention obtenue',
            'poursuite_etudes': 'Poursuite d\'études',
            'type_poursuite': 'Type de poursuite',
        }

class ThemeForm(forms.ModelForm):
    class Meta:
        model = Theme
        fields = ['nom', 'description', 'classes', 'visible_eleves', 'ressources_html', 'ordre']
        widgets = {
            'nom': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ex: DTU 20.1 - Maçonnerie'
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Description courte du thème...'
            }),
            'classes': forms.SelectMultiple(attrs={'class': 'form-control'}),
            'visible_eleves': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'ressources_html': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 10,
                'placeholder': 'Collez ici votre code HTML (iframes Canva, YouTube, liens, images...)',
                'style': 'font-family: monospace; font-size: 0.9rem;'
            }),
            'ordre': forms.NumberInput(attrs={'class': 'form-control'}),
        }
        labels = {
            'nom': 'Nom du thème',
            'description': 'Description',
            'classes': 'Classes',
            'visible_eleves': 'Visible pour les élèves',
            'ressources_html': '📎 Ressources intégrées (HTML/iframes)',
            'ordre': 'Ordre d\'affichage',
        }

# --- AJOUT DU FORMULAIRE MANQUANT ---
class PFMPForm(forms.ModelForm):
    class Meta:
        model = PFMP
        fields = ['classes', 'titre', 'description', 'date_debut', 'date_fin', 'type_contenu', 'fichier', 'lien_externe', 'code_iframe']
        widgets = {
            'classes': forms.SelectMultiple(attrs={'class': 'form-control', 'size': '5'}),
            'titre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ex: Stage Janvier'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'date_debut': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'date_fin': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'type_contenu': forms.Select(attrs={'class': 'form-control'}),
            'fichier': forms.FileInput(attrs={'class': 'form-control'}),
            'lien_externe': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://...'}),
            'code_iframe': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': '<iframe...>'}),
        }

    def __init__(self, *args, **kwargs):
        super(PFMPForm, self).__init__(*args, **kwargs)
        # C'est ici qu'on désactive l'obligation des dates
        self.fields['date_debut'].required = False
        self.fields['date_fin'].required = False
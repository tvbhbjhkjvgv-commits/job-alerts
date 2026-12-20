from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from rest_framework import serializers as s
from .models import Profile, Search
from .locations import COUNTRIES
from job_match_runner import role_title_pattern, avoidable_stacks


def tags(n=50):
    return s.ListField(
        child=s.CharField(max_length=80), max_length=n, required=False, default=list
    )


class Settings(s.ModelSerializer):
    experience_years = s.FloatField(min_value=0, max_value=50)
    skills = tags(150)
    quiet_start = s.IntegerField(min_value=0, max_value=23)
    quiet_end = s.IntegerField(min_value=0, max_value=23)

    class Meta:
        model = Profile
        fields = [
            "name",
            "experience_years",
            "skills",
            "enabled",
            "zone",
            "quiet_start",
            "quiet_end",
            "trial_until",
            "suppressed",
        ]
        read_only_fields = ["trial_until", "suppressed"]

    def validate_zone(self, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise s.ValidationError("Unknown time zone.")
        return value

    def validate_skills(self, value):
        if not value:
            raise s.ValidationError("Enter at least one skill.")
        return list(dict.fromkeys(v.lower() for v in value))

    def validate_experience_years(self, value):
        if not 0 <= value <= 50:
            raise s.ValidationError("Use a number from 0 to 50.")
        return value


class Region(s.Serializer):
    country = s.ChoiceField(choices=[*COUNTRIES, "*"])
    cities = tags(25)
    areas = tags(25)


class Rules(s.Serializer):
    regions = Region(many=True, required=False, allow_empty=False, max_length=25)
    remote_scope = s.ChoiceField(
        choices=["off", "same", "country", "worldwide", "only_global"], required=False
    )
    max_posted_days = s.IntegerField(min_value=0, max_value=365, default=0)
    min_evidence = s.IntegerField(min_value=1, max_value=20, default=1)
    roles = tags(25)
    cities = tags(100)
    must_have = tags()
    exclude_title_words = tags()
    avoid_stacks = tags()
    companies = tags(100)
    python_rules = s.BooleanField(default=False)
    remote_india = s.BooleanField(default=True)
    must_mode = s.ChoiceField(choices=["any", "all"], default="any")
    min_match = s.IntegerField(min_value=0, max_value=100, default=60)
    age_hours = s.IntegerField(min_value=0, max_value=8760, default=0)
    mode = s.ChoiceField(choices=["", "remote", "hybrid", "on-site"], default="")

    def validate(self, attrs):
        if "regions" in attrs:
            regs = attrs["regions"]
            codes = [row["country"] for row in regs]
            if len(set(codes)) != len(codes) or (
                "*" in codes
                and (len(regs) != 1 or regs[0]["cities"] or regs[0].get("areas"))
            ):
                raise s.ValidationError("Choose distinct countries or all countries.")
            if len([city for row in regs for city in row["cities"]]) > 100:
                raise s.ValidationError("Choose at most 100 cities.")
            attrs["cities"] = list(
                dict.fromkeys(city for row in regs for city in row["cities"])
            )
            attrs["remote_india"] = False
            if attrs.get("remote_scope") == "off" and attrs.get("mode") == "remote":
                raise s.ValidationError("Choose a remote area for remote work.")
        if not any(role_title_pattern(r) for r in attrs.get("roles", [])):
            raise s.ValidationError("Enter a job title.")
        if (
            not attrs.get("regions")
            and not attrs.get("cities")
            and not attrs.get("remote_india", True)
        ):
            raise s.ValidationError("Choose a city or allow remote work.")
        if set(attrs.get("avoid_stacks", [])) - set(avoidable_stacks()):
            raise s.ValidationError("Unknown job family.")
        return attrs


class SavedSearch(s.ModelSerializer):
    rules = Rules()

    class Meta:
        model = Search
        fields = ["id", "name", "frequency", "enabled", "rules", "checked"]
        read_only_fields = ["checked"]

    def create(self, validated_data):
        rules = validated_data.pop("rules")
        return Search.objects.create(rules=rules, **validated_data)

    def update(self, instance, validated_data):
        instance.rules = validated_data.pop("rules", instance.rules)
        return super().update(instance, validated_data)
